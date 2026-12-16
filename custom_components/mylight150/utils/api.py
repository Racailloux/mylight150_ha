"""API client for the mylight150 service."""

from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

from requests import Response, Session
from requests.exceptions import RequestException

from .api_const import (
    API_SUBSCRIPTION_KEY,
    API_URL,
    OAUTH_CLIENT_ID,
    OAUTH_POLICY_NAME,
    OAUTH_REDIRECT_URI,
    OAUTH_SCOPE,
    OAUTH_URL,
)

# User-Agent sent on OAuth and API requests
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

# Query string of a URL found in a text (state, csrf_token, tx... must not be logged)
_URL_QUERY_RE = re.compile(r"\?[^\s'\")]*")

# Timeouts (connect, read) in seconds of every login/refresh request.
LOGIN_TIMEOUT = (10, 30)
# Timeout in seconds of an API request.
API_TIMEOUT = 15
# Margin (seconds) so that an access token does not expire during an API call
TOKEN_EXPIRY_MARGIN = 30
# Clock offset (seconds) between local and server time that triggers a warning
CLOCK_OFFSET_WARNING = 10
# Access token lifetime (seconds)
DEFAULT_TOKEN_LIFETIME = 3600.0
# Refresh token lifetime assumed when the server does not send one (seconds)
DEFAULT_REFRESH_LIFETIME = 86400.0
# Pause (seconds) before trying to log in again after a failed login/refresh
LOGIN_COOLDOWN = 120.0

# API call retry policy (1 try & 1 retry)
RETRY_DELAY = 2.0  # seconds to wait before the retry
RETRY_AFTER_MAX = 10.0  # cap (seconds) applied to a Retry-After header
TRANSIENT_STATUSES = {429, 502, 503, 504}  # HTTP statuses worth a retry

# Token file format version
TOKENS_FILE_VERSION = 1

_LOGGER = logging.getLogger(__name__)


class ExecutorHost(Protocol):
    """Anything able to run a blocking function in an executor.

    `async_add_executor_job(target, *args)` runs `target(*args)` in an executor and
    returns an awaitable with its result.
    """

    def async_add_executor_job(
        self, target: Callable[..., Any], *args: Any
    ) -> Awaitable[Any]: ...


class Mylight150AuthError(Exception):
    """Raised when authentication fails (bad credentials, expired tokens...)."""


class Mylight150ApiError(Exception):
    """Raised when an API call fails."""


class _TransientApiError(Mylight150ApiError):
    """Temporary failure worth one retry (network error, 429, 502-504)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class Mylight150ApiClient:
    """Async client for the mylight150 API."""

    def __init__(
        self,
        hass: ExecutorHost,
        username: str,
        password: str,
        tokens_path: str | None = None,
    ) -> None:
        self._hass = hass
        self._username = username
        self._password = password
        self._time_offset = 0.0
        # Long-lived session, used ONLY by API calls
        self._session: Session = Session()
        # Token & token expiration storage
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._token_expires_at: float = 0.0
        self._refresh_token_expires_at: float = 0.0
        self._token_lock = asyncio.Lock()
        # Login suspension after a failed login/refresh (time.monotonic() deadline)
        self._login_blocked_until = 0.0
        self._login_block_error: Mylight150AuthError | Mylight150ApiError | None = None
        # Path of the JSON token file (None disables backup/restore)
        self._tokens_path = tokens_path

    async def async_login_test(self) -> bool:
        """Full OAuth2 PKCE login flow. Returns True on success or Exception."""
        _LOGGER.debug("Starting login test...")
        # Test connection from zero: avoid token validity checks
        async with self._token_lock:
            await self._async_login()
        _LOGGER.debug("Test login successful!")
        return True

    async def async_get_token(self) -> str:
        """Return a valid access token, or None if failed. Refreshing or re-logging if needed."""
        async with self._token_lock:
            return await self._async_get_token_unlocked()

    async def _async_get_token_unlocked(self) -> str:
        """Check/refresh/login logic. Must be called with the token lock held."""
        now = datetime.now(UTC).timestamp() + TOKEN_EXPIRY_MARGIN
        _LOGGER.debug(
            "Current tokens validities: (current time: %s) "
            "Access token: %s / Refresh token: %s",
            now,
            self._token_expires_at,
            self._refresh_token_expires_at,
        )

        # Check if access token is still valid
        if self._access_token and self._token_expires_at > (now + self._time_offset):
            return self._access_token

        # A new token is needed: fail fast if a recent login/refresh failed
        self._raise_if_login_suspended()

        try:
            # Access token expired, check if refresh token is still valid
            if self._refresh_token and self._refresh_token_expires_at > (
                now + self._time_offset
            ):
                _LOGGER.debug(
                    "Access token expired but refresh token still available, refreshing..."
                )
                token = await self._async_refresh_access_token()
            else:
                # Everything expired, do a full OAuth2 PKCE login
                _LOGGER.debug("No valid token, performing full login...")
                token = await self._async_login()
        except (Mylight150AuthError, Mylight150ApiError) as err:
            self._suspend_login(err)
            raise

        self._login_blocked_until = 0.0
        self._login_block_error = None
        return token

    def _raise_if_login_suspended(self) -> None:
        """Fail fast, without any request, while a recent failure is cooling down."""
        err = self._login_block_error
        remaining = self._login_blocked_until - time.monotonic()
        if err is None or remaining <= 0:
            return
        message = f"Login suspended for {remaining:.0f}s after: {err}"
        if isinstance(err, Mylight150AuthError):
            raise Mylight150AuthError(message)
        raise Mylight150ApiError(message)

    def _suspend_login(self, err: Mylight150AuthError | Mylight150ApiError) -> None:
        """Remember a failed login/refresh and suspend new attempts for a while."""
        self._login_blocked_until = time.monotonic() + LOGIN_COOLDOWN
        self._login_block_error = err
        if isinstance(err, Mylight150AuthError):
            _LOGGER.warning(
                "Login rejected: %s. Next attempt in %.0fs at the "
                "earliest, check the account credentials.",
                err,
                LOGIN_COOLDOWN,
            )

    async def async_call_api(self, endpoint: str) -> dict[str, Any]:
        """Call API endpoint through request in an executor thread (1 try & 1 retry)."""
        _LOGGER.debug("Starting async API call for endpoint %s", endpoint)
        for attempt in range(2):  # 1 try & 1 retry
            token = await self.async_get_token()  # fresh token on each attempt
            try:
                return await self._hass.async_add_executor_job(
                    self._sync_call_api, endpoint, token
                )
            except Mylight150AuthError as err:
                # The API rejected this token: invalidate it, retry with a fresh one
                async with self._token_lock:
                    if self._access_token == token:
                        self._access_token = None
                        self._token_expires_at = 0.0
                if attempt == 1:
                    _LOGGER.warning("API call failed on %s: %s", endpoint, err)
                    raise
                _LOGGER.debug(
                    "Token rejected on %s, retrying with a fresh token", endpoint
                )
            except _TransientApiError as err:
                if attempt == 1:
                    _LOGGER.warning("API call failed on %s: %s", endpoint, err)
                    raise
                delay = min(err.retry_after or RETRY_DELAY, RETRY_AFTER_MAX)
                _LOGGER.debug("%s — retrying in %.0fs", err, delay)
                await asyncio.sleep(delay)
        # Unreachable: the 2nd attempt always returns or raises (for type checkers)
        raise Mylight150ApiError(f"API call failed on {endpoint}")

    def _sync_call_api(self, endpoint: str, token: str) -> dict[str, Any]:
        """Call API endpoint and return the response data."""
        url = f"{API_URL}{endpoint}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Ocp-Apim-Subscription-Key": API_SUBSCRIPTION_KEY,
            "Accept": "application/json, text/plain, */*",
            "Origin": OAUTH_REDIRECT_URI,
            "Referer": OAUTH_REDIRECT_URI,
            "X-client-Type": "Web",
            "User-Agent": USER_AGENT,
        }

        try:
            response = self._session.get(url, headers=headers, timeout=API_TIMEOUT)
            if response.status_code == 200:
                return response.json()
        except RequestException as err:
            raise _TransientApiError(f"Request failed on {endpoint}: {err}") from err

        status = response.status_code
        if status == 401:
            raise Mylight150AuthError(f"API rejected the token on {endpoint}")
        if status in TRANSIENT_STATUSES:
            raise _TransientApiError(
                f"API error {status} on {endpoint}", self._parse_retry_after(response)
            )
        raise Mylight150ApiError(f"API error {status} on {endpoint}")

    @staticmethod
    def _parse_retry_after(response: Response) -> float | None:
        """Return the Retry-After header in seconds, or None if absent/not numeric."""
        try:
            value = float(response.headers.get("Retry-After", ""))
        except ValueError:
            return None
        return value if 0 <= value < float("inf") else None

    # OAuth2 PKCE login flow
    async def _async_login(self) -> str:
        """Call full B2C login through request in an executor thread."""
        _LOGGER.debug("Starting executor thread to proceed to a full login...")
        try:
            return await self._hass.async_add_executor_job(self._sync_login)
        except RequestException as err:
            raise Mylight150ApiError(
                f"Login request failed: {self._redact_text(str(err))}"
            ) from err

    def _sync_login(self) -> str:
        """Run the blocking login flow in a throwaway OAuth session."""
        session = self._new_oauth_session()
        try:
            return self._login_flow(session)
        finally:
            session.close()

    def _login_flow(self, session: Session) -> str:
        """Chain the 4 login steps and return the new access token."""
        code_verifier, code_challenge = self._new_pkce()
        state = secrets.token_urlsafe(16)
        csrf_token, trans_token = self._login_authorize(session, code_challenge, state)
        self._login_credentials(session, csrf_token, trans_token)
        auth_code = self._login_confirm(session, csrf_token, trans_token, state)
        return self._login_token(session, code_verifier, auth_code)

    @staticmethod
    def _new_pkce() -> tuple[str, str]:
        """Return a new PKCE (code_verifier, code_challenge) pair."""
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        return code_verifier, code_challenge

    def _check_step(
        self,
        step: str,
        response: Response,
        expected: int,
        *,
        credentials_involved: bool,
    ) -> None:
        """Log and raise a typed error if a login step did not answer `expected`."""
        if response.status_code == expected:
            return
        _LOGGER.warning("%s failed! Response code: %s", step, response.status_code)
        _LOGGER.debug("Response text: %s", response.text[:200])
        raise self._login_failure(
            step, response, credentials_involved=credentials_involved
        )

    def _login_authorize(
        self, session: Session, code_challenge: str, state: str
    ) -> tuple[str, str]:
        """Step 1: open the authorize form and return the (csrf, trans) cookies."""
        form_url = self._build_url(
            f"{OAUTH_URL}/oauth2/v2.0/authorize",
            {
                "client_id": OAUTH_CLIENT_ID,
                "scope": OAUTH_SCOPE,
                "redirect_uri": OAUTH_REDIRECT_URI,
                "response_type": "code",
                "response_mode": "fragment",
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "state": state,
            },
        )

        response = session.get(form_url, timeout=LOGIN_TIMEOUT)
        # No credentials sent yet: never an authentication error
        self._check_step("Step 1", response, 200, credentials_involved=False)

        csrf_token = self._get_cookie(session, "x-ms-cpim-csrf")
        trans_token = self._get_cookie(session, "x-ms-cpim-trans")
        if not csrf_token or not trans_token:
            _LOGGER.warning("Step 1 failed! Missing token")
            raise Mylight150ApiError("Step 1: Missing token")
        return csrf_token, trans_token

    def _login_credentials(
        self, session: Session, csrf_token: str, trans_token: str
    ) -> None:
        """Step 2: post the username and password to the self-asserted endpoint."""
        self_asserted_url = self._build_url(
            f"{OAUTH_URL}/SelfAsserted",
            {"tx": f"StateProperties={trans_token}", "p": OAUTH_POLICY_NAME},
        )
        headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "X-CSRF-TOKEN": csrf_token,
            "x-ms-cpim-csrf": csrf_token,
            "x-ms-cpim-trans": trans_token,
        }
        data = {
            "request_type": "RESPONSE",
            "signInName": self._username,
            "password": self._password,
        }

        response = session.post(
            self_asserted_url, data=data, headers=headers, timeout=LOGIN_TIMEOUT
        )
        self._check_step("Step 2", response, 200, credentials_involved=True)

    def _login_confirm(
        self, session: Session, csrf_token: str, trans_token: str, state: str
    ) -> str:
        """Step 3: confirm the sign-in and return the auth code of the redirect."""
        confirmation_url = self._build_url(
            f"{OAUTH_URL}/api/CombinedSigninAndSignup/confirmed",
            {
                "rememberMe": "true",
                "csrf_token": csrf_token,
                "tx": f"StateProperties={trans_token}",
                "p": OAUTH_POLICY_NAME,
                "diags": "",
            },
        )
        headers = {
            "X-CSRF-TOKEN": csrf_token,
            "x-ms-cpim-trans": trans_token,
        }

        response = session.get(
            confirmation_url,
            headers=headers,
            allow_redirects=False,
            timeout=LOGIN_TIMEOUT,
        )
        self._check_step("Step 3", response, 302, credentials_involved=True)

        return self._parse_redirect(response.headers.get("Location", ""), state)

    def _parse_redirect(self, redirect_url: str, state: str) -> str:
        """Check the step 3 redirect (fragment, state, error) and return its code."""
        if "#" not in redirect_url:
            _LOGGER.warning(
                "Step 3 failed! No fragment in redirect URL: %s",
                self._redact_url(redirect_url),
            )
            raise Mylight150ApiError("Step 3: Missing fragment in redirect URL")
        fragment = redirect_url.split("#", 1)[1]
        params = parse_qs(fragment)
        returned_state = params.get("state", [None])[0]
        if returned_state is None:
            _LOGGER.debug("Step 3: no state returned by the server")
        elif returned_state != state:
            _LOGGER.warning(
                "Step 3 failed! The state returned does not match the request"
            )
            raise Mylight150ApiError("Step 3: state mismatch in redirect URL")
        auth_code = params.get("code", [None])[0]
        if not auth_code:
            error = params.get("error", [None])[0]
            if error:
                _LOGGER.warning(
                    "Step 3 failed! The server returned the error '%s'", error
                )
                _LOGGER.debug(
                    "Error description: %s",
                    params.get("error_description", [""])[0][:200],
                )
                if error in ("server_error", "temporarily_unavailable"):
                    raise _TransientApiError(f"Step 3: server error '{error}'")
                raise Mylight150AuthError(
                    f"Step 3: '{error}' returned instead of an auth_code"
                )
            _LOGGER.warning(
                "Step 3 failed! Missing auth_code in redirect URL: %s",
                self._redact_url(redirect_url),
            )
            raise Mylight150AuthError("Step 3: Missing auth_code in redirect URL")
        return auth_code

    def _login_token(self, session: Session, code_verifier: str, auth_code: str) -> str:
        """Step 4: exchange the auth code for tokens and return the access token."""
        token_url = f"{OAUTH_URL}/oauth2/v2.0/token"
        data = {
            "grant_type": "authorization_code",
            "client_id": OAUTH_CLIENT_ID,
            "scope": OAUTH_SCOPE,
            "code_verifier": code_verifier,
            "code": auth_code,
            "redirect_uri": OAUTH_REDIRECT_URI,
        }

        response = session.post(
            token_url, data=data, allow_redirects=False, timeout=LOGIN_TIMEOUT
        )
        self._check_step("Step 4", response, 200, credentials_involved=True)

        # Use HTTP response to calculate the time offset between local and server time
        self._update_time_offset(response)

        token_data = self._parse_token_response(response)
        access_token = token_data.get("access_token")
        if not access_token or not isinstance(access_token, str):
            _LOGGER.warning(
                "Step 4 failed! Missing access_token in response (%s)",
                self._token_error_summary(token_data),
            )
            raise Mylight150AuthError("Step 4: Missing access_token in response")

        # Full login: forget the previous refresh token before storing the new one
        self._refresh_token = None
        self._refresh_token_expires_at = 0.0
        self._store_token_response(token_data)
        _LOGGER.debug("Successful login!")
        return access_token

    # Cleanup methods
    async def async_close(self) -> None:
        """Close the long-lived API session (call on config entry unload)."""
        await self._hass.async_add_executor_job(self._session.close)

    # Helper methods
    @staticmethod
    def _redact_url(url: str) -> str:
        """Keep only scheme://host/path of a URL."""
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}{parts.path}"

    @staticmethod
    def _redact_text(text: str) -> str:
        """Mask the query string of any URL in a text (e.g. a requests error)."""
        return _URL_QUERY_RE.sub("?<redacted>", text)

    @staticmethod
    def _token_error_summary(token_data: dict[str, Any]) -> str:
        """Describe an unusable token response without ever printing its values."""
        error = token_data.get("error")
        if isinstance(error, str):
            return f"error '{error[:50]}'"
        return f"fields {sorted(token_data)}"

    @staticmethod
    def _build_url(base: str, params: dict[str, str]) -> str:
        """Build a URL with an encoded query string.

        ':', '/' and '=' stay readable (redirect_uri, StateProperties=...), anything
        else that is special in a query string (&, +, #, %, spaces) is encoded.
        """
        return f"{base}?{urlencode(params, quote_via=quote_plus, safe=':/=')}"

    @staticmethod
    def _get_cookie(session: Session, name: str) -> str | None:
        """Return a cookie value, tolerating duplicates (several domains/paths)."""
        values = [cookie.value for cookie in session.cookies if cookie.name == name]
        if len(values) > 1:
            _LOGGER.debug(
                "Cookie %s found %d times, using the last one", name, len(values)
            )
        return values[-1] if values else None

    def _login_failure(
        self, step: str, response: Response, *, credentials_involved: bool
    ) -> Exception:
        """Classify a failed login step: server-side problem or rejected credentials."""
        status = response.status_code
        if status == 429 or status >= 500:
            return _TransientApiError(
                f"{step} failed: {status}", self._parse_retry_after(response)
            )
        if credentials_involved:
            return Mylight150AuthError(f"{step} failed: {status}")
        return Mylight150ApiError(f"{step} failed: {status}")

    # Token refresh methods
    async def _async_refresh_access_token(self) -> str:
        """Call refresh access token process through request in an executor thread."""
        _LOGGER.debug("Starting executor thread to proceed to an access token refresh")
        try:
            return await self._hass.async_add_executor_job(
                self._sync_refresh_access_token
            )
        except RequestException as err:
            raise Mylight150ApiError(
                f"Token refresh request failed: {self._redact_text(str(err))}"
            ) from err

    def _sync_refresh_access_token(self) -> str:
        """Use refresh_token to get a new access_token."""
        url = f"{OAUTH_URL}/oauth2/v2.0/token"
        data = {
            "grant_type": "refresh_token",
            "client_id": OAUTH_CLIENT_ID,
            "refresh_token": self._refresh_token,
            "scope": OAUTH_SCOPE,
        }

        session = self._new_oauth_session()
        try:
            response = session.post(
                url, data=data, allow_redirects=False, timeout=LOGIN_TIMEOUT
            )
        finally:
            session.close()
        if response.status_code != 200:
            if response.status_code == 429 or response.status_code >= 500:
                # Server-side problem: keep the refresh token
                raise _TransientApiError(
                    f"Token refresh failed ({response.status_code})",
                    self._parse_retry_after(response),
                )
            _LOGGER.debug(
                "Token refresh rejected (%s), will try a full login.",
                response.status_code,
            )
            _LOGGER.debug("Response text: %s", response.text[:200])
            # The refresh token is no longer usable: forget it
            self._refresh_token = None
            self._refresh_token_expires_at = 0.0
            return self._sync_login()

        # Keep the server clock offset fresh (also measured on every refresh)
        self._update_time_offset(response)

        token_data = self._parse_token_response(response)
        access_token = token_data.get("access_token")

        if not access_token or not isinstance(access_token, str):
            _LOGGER.debug(
                "Access token not found during refresh (%s), will try a full login.",
                self._token_error_summary(token_data),
            )
            return self._sync_login()

        self._store_token_response(token_data)

        _LOGGER.debug("Token refreshed successfully!")
        return access_token

    # Token persistency file methods
    async def async_load_tokens(self) -> bool:
        """Reload tokens from the file at startup."""
        async with self._token_lock:
            if not self._tokens_path:
                return False
            restored = await self._hass.async_add_executor_job(self._load_tokens_sync)
            if restored:
                _LOGGER.debug("Token file restored from file")
            else:
                _LOGGER.debug("No usable token file, a full login will be needed")
            return restored

    async def async_clear_tokens(self) -> None:
        """Delete the token file (e.g. after a credential change)."""
        async with self._token_lock:
            self._access_token = None
            self._refresh_token = None
            self._token_expires_at = 0.0
            self._refresh_token_expires_at = 0.0
            if not self._tokens_path:
                return
            await self._hass.async_add_executor_job(self._clear_tokens_sync)

    # Store tokens and expirations from a token response
    def _store_token_response(self, token_data: dict[str, Any]) -> None:
        # Server time = local clock corrected by the measured offset
        now_server = datetime.now(UTC).timestamp() + self._time_offset
        not_before = self._to_seconds(token_data.get("not_before")) or now_server

        self._access_token = token_data["access_token"]
        self._token_expires_at = not_before + (
            self._to_seconds(token_data.get("expires_in")) or DEFAULT_TOKEN_LIFETIME
        )

        refresh_token = token_data.get("refresh_token")
        if isinstance(refresh_token, str) and refresh_token:
            self._refresh_token = refresh_token
        refresh_expires_in = self._to_seconds(
            token_data.get("refresh_token_expires_in")
        )
        if refresh_expires_in is not None:
            self._refresh_token_expires_at = not_before + refresh_expires_in
        elif self._refresh_token and self._refresh_token_expires_at <= 0:
            # Server sent no refresh lifetime: assume a default one
            self._refresh_token_expires_at = not_before + DEFAULT_REFRESH_LIFETIME

        # Persist the new tokens so a restart does not lose them
        self._save_tokens()

    # Tokens file methods
    def _save_tokens(self) -> None:
        """Write the current tokens to the tokens file."""
        if not self._tokens_path or not self._refresh_token:
            return
        payload = {
            "version": TOKENS_FILE_VERSION,
            "saved_at": datetime.now(UTC).isoformat(),
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "token_expires_at": self._token_expires_at,
            "refresh_token_expires_at": self._refresh_token_expires_at,
            "time_offset": self._time_offset,
        }
        try:
            tokens_dir = os.path.dirname(self._tokens_path)
            if tokens_dir:
                os.makedirs(tokens_dir, exist_ok=True)
            # Atomic write: write to a temp file, then replace the file
            fd, tmp_path = tempfile.mkstemp(
                dir=tokens_dir or ".", prefix=".mylight150_tokens_", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\r\n") as f:
                    json.dump(payload, f, indent=4)
                os.replace(tmp_path, self._tokens_path)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            _LOGGER.debug("Token saved to file")
        except OSError as err:
            _LOGGER.warning("Could not save the token file: %s", err)

    def _load_tokens_sync(self) -> bool:
        """Load tokens from the tokens file. Return True when usable."""
        path = self._tokens_path
        if not path:
            return False
        try:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as err:
            _LOGGER.warning("Unreadable token file, ignoring it: %s", err)
            return False

        if not isinstance(payload, dict):
            _LOGGER.warning("Invalid token file format, ignoring it.")
            return False
        if payload.get("version") != TOKENS_FILE_VERSION:
            _LOGGER.debug("Token file from another version, ignoring it.")
            return False

        refresh_token = payload.get("refresh_token")
        access_token = payload.get("access_token")
        if not isinstance(refresh_token, str) or not refresh_token:
            return False

        token_expires_at = self._to_seconds(payload.get("token_expires_at")) or 0.0
        refresh_expires_at = (
            self._to_seconds(payload.get("refresh_token_expires_at")) or 0.0
        )
        time_offset = self._to_seconds(payload.get("time_offset")) or 0.0

        # Trust the refresh token even if its recorded expiry looks stale: the
        # server is the only authority. A full login will handle a real rejection.
        self._refresh_token = refresh_token
        self._refresh_token_expires_at = max(refresh_expires_at, 1.0)
        if (
            isinstance(access_token, str)
            and access_token
            # Only restore the access token while it is still valid
            and token_expires_at > datetime.now(UTC).timestamp() + TOKEN_EXPIRY_MARGIN
        ):
            self._access_token = access_token
            self._token_expires_at = token_expires_at
        self._time_offset = time_offset
        return True

    def _clear_tokens_sync(self) -> None:
        """Delete the tokens file, best-effort."""
        if not self._tokens_path:
            return
        try:
            os.unlink(self._tokens_path)
            _LOGGER.debug("Tokens file deleted")
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOGGER.warning("Could not delete the tokens file: %s", err)

    @staticmethod
    def _to_seconds(value: Any) -> float | None:
        """Return value as a finite, non-negative number of seconds, else None."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if 0 <= number < float("inf") else None

    @staticmethod
    def _parse_token_response(response: Response) -> dict[str, Any]:
        """Return the /token JSON body as a dict ({} if it is not valid JSON object)."""
        try:
            token_data = response.json()
        except ValueError:
            return {}
        return token_data if isinstance(token_data, dict) else {}

    @staticmethod
    def _new_oauth_session() -> Session:
        """Return a throwaway session for ONE OAuth exchange (never stored)."""
        session = Session()
        session.headers.update({"User-Agent": USER_AGENT})
        return session

    def _update_time_offset(self, response: Response) -> None:
        """Compute the offset between the local clock and the server clock."""
        date_header = response.headers.get("Date")
        if not date_header:
            return  # Keep the last known offset

        try:
            server_time = email.utils.parsedate_to_datetime(date_header)
        except (TypeError, ValueError):
            _LOGGER.debug("Unreadable Date header, keeping last clock offset.")
            return
        if server_time.tzinfo is None:
            server_time = server_time.replace(tzinfo=UTC)

        local_time = datetime.now(UTC)
        offset = (server_time - local_time).total_seconds()
        _LOGGER.debug("Clock offset measured: %.1f seconds.", offset)

        # Warn only when the offset becomes significant
        if (
            abs(offset) > CLOCK_OFFSET_WARNING
            and abs(self._time_offset) <= CLOCK_OFFSET_WARNING
        ):
            _LOGGER.warning(
                "Clock offset detected: %.1f seconds. Check your system time.",
                offset,
            )
        self._time_offset = offset

from __future__ import annotations

# --- API ---
API_URL = "https://mltcore-prd-apim.azure-api.net/me"
API_SUBSCRIPTION_KEY = "40aadf2a4bed4231a70c5bb45790a5ed"

# --- OAuth/JWT ---
OAUTH_TENANT_NAME = "mylightb2cprd"
OAUTH_CLIENT_ID = "13cb2062-2b0f-4b72-a84c-a5bcb998e714"
OAUTH_SCOPE = f"{OAUTH_CLIENT_ID} openid profile offline_access"
OAUTH_POLICY_NAME = "B2C_1A_MYLIGHTSYSTEMS_signup_signin"
OAUTH_URL = f"https://{OAUTH_TENANT_NAME}.b2clogin.com/{OAUTH_TENANT_NAME}.onmicrosoft.com/{OAUTH_POLICY_NAME}"
OAUTH_REDIRECT_URI = "https://client.mylight150.com/"

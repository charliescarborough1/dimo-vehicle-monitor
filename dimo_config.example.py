"""Settings template. Copy to dimo_config.py and fill in your values.

dimo_config.py is gitignored. Environment variables with the same names
override anything set here (that is how the GitHub Actions workflow passes them in).
"""

# --- Required ----------------------------------------------------------------
DIMO_CLIENT_ID = "0x..."                  # your developer license's client ID
DIMO_DOMAIN = "http://localhost:3000"     # a redirect URI registered on the license
DIMO_API_KEY = "..."                      # the license's API key. Keep this secret.
DIMO_TOKEN_ID = "..."                     # the vehicle's token ID (a number)

# --- Optional ----------------------------------------------------------------
DIMO_UNITS = "imperial"                   # "imperial" (F, mph, psi) or "metric" (C, km/h, kPa)

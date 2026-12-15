"""Constants for integration_blueprint."""

from datetime import timedelta
from logging import Logger, getLogger
from typing import Final

LOGGER: Logger = getLogger(__package__)

DOMAIN: Final[str] = "petnovations"
ATTRIBUTION: Final[str] = "Data provided by PetNovations Ltd."

HOST: Final[str] = "iot.petnovations.com"
ENDPOINT_REFRESH: Final[str] = "/facade/v1/mobile-user/refreshToken/v2"
# The "facade" service signs x-render-t relative to its /facade/v1/ base URL, so
# the signing path omits that prefix (verified against captured app traffic).
ENDPOINT_REFRESH_SIGN_PATH: Final[str] = "mobile-user/refreshToken/v2"

# Access tokens live 30 minutes; renew this long before the server-reported
# expiry so a request is never sent with a token that expires in flight.
TOKEN_REFRESH_MARGIN: Final[timedelta] = timedelta(seconds=60)
# Pause before re-trying a refresh the backend explicitly rejected, so one stray
# rejection cannot force the user through the SMS login again.
REFRESH_REJECT_RETRY_DELAY: Final[float] = 3.0

# Polling cadence. The cloud can refuse a client for a while, answering every
# request with a gateway ``403 Forbidden`` although its credentials are valid.
# Polling the device and the notification feed every 30 s (~5,800 requests/day)
# got this integration refused about 21 hours (~5,000 requests) after each
# login, which points at a request budget, so stay well below that volume. For
# comparison the app polls the feed every 5 minutes.
SCAN_INTERVAL_ACTIVE: Final[timedelta] = timedelta(seconds=30)  # cycle running
SCAN_INTERVAL_IDLE: Final[timedelta] = timedelta(seconds=60)
NOTIFICATION_INTERVAL: Final[timedelta] = timedelta(minutes=2)
# How often to probe while the cloud is refusing requests (403).
LOCKOUT_RETRY_INTERVAL: Final[timedelta] = timedelta(minutes=5)

# Config entry keys
CONF_SECRET: Final[str] = "secret"

# App-global HMAC signing secret, embedded in the mobile app. Verified to sign
# the pre-account login flow, so it is the same for every user. Users can still
# override it in the manual config-flow step.
DEFAULT_SECRET: Final[str] = (
    "Cnwtyp59thizin5X9mFDr5F9iFey5X9mFScuitFk25nFurr5ccpt59cetFnu5XPMENDE25FPFEFVR2UsrFwt"
)

# Request signing (see signing.py and docs/SIGNATURE_ALGORITHM.md).
# Derivation parameters by environment: "index-prefix-suffix".
DERIVATION_PARAMS: Final[dict[str, str]] = {
    "dev": "0-1b-Mg",
    "staging": "28-wq-0C",
    "production": "56-Yt-x3",
}
# Static AES-CBC key used to encrypt the x-pm-en-dec timestamp header.
AES_KEY: Final[str] = "P-3Rp6d81Kw9a3Z-CyvWH0WXRieyITk6"
# Value sent in the x-pm-en-ver header.
EN_VER: Final[str] = "1.0.0"

# Cat-activation clean delay. The app offers 5-30 minutes in 5-minute steps.
CAT_DELAY_MIN: Final[int] = 5
CAT_DELAY_MAX: Final[int] = 30
CAT_DELAY_STEP: Final[int] = 5
# Multiplier applied when reading/writing the ``catDelay`` field. The slider works
# in minutes; set this to 60 if the device turns out to store the delay in seconds.
CAT_DELAY_SCALE: Final[int] = 1

# Approximate duration of a full clean cycle, used as the default for the
# adjustable "Run time" number that drives the remaining-time / finishes-at
# estimates from the device's reported ``progress`` percentage.
CLEAN_CYCLE_SECONDS: Final[int] = 30 * 60
# Bounds for the adjustable "Run time" number (minutes).
RUN_TIME_MIN_MINUTES: Final[int] = 5
RUN_TIME_MAX_MINUTES: Final[int] = 60
RUN_TIME_STEP_MINUTES: Final[int] = 5
DEFAULT_RUN_TIME_MINUTES: Final[int] = CLEAN_CYCLE_SECONDS // 60

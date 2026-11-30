"""Constants for NeoHub Tools."""

DOMAIN = "neohub_tools"

CONF_CODE = "code"
DEFAULT_HOST = "local-neohub-custom"
DEFAULT_PORT = 8080

SIGNAL_STATE = f"{DOMAIN}_state"
SIGNAL_ZONE = f"{DOMAIN}_zone_{{}}_{{}}"  # session_id, zone_number

SERVICE_BYPASS_ZONE = "bypass_zone"
ATTR_ZONE = "zone"
ATTR_BYPASS = "bypass"
ATTR_SESSION_ID = "session_id"
ATTR_PARTITION = "partition"

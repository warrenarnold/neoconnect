"""Constants for NeoConnect (DSC PowerSeries Neo via the NeoConnect add-on)."""

DOMAIN = "neoconnect"

CONF_SSL = "ssl"
CONF_ACCESS_TOKEN = "access_token"
CONF_BYPASS_CODE = "bypass_code"

DEFAULT_HOST = "local-neoconnect"
DEFAULT_PORT = 8080
DEFAULT_SSL = False

SIGNAL_STATE_UPDATED = f"{DOMAIN}_state_updated"
SIGNAL_CONNECTION_STATE = f"{DOMAIN}_connection_state"
SIGNAL_EXTRAS_UPDATED = f"{DOMAIN}_extras_updated"  # zone attributes / trouble flags refreshed

# Integrations NeoConnect replaces. Their entities are moved across (same entity IDs) on setup.
LEGACY_DOMAINS = ("neohub", "neohub_tools")

RESYNC_INTERVAL = 60          # s: ask the add-on for full state while quiet
ZONE_STATUS_INTERVAL = 300    # s: poll per-zone trouble flags (battery, supervision, tamper, fault)
ZONE_ATTRS_RETRY = 120        # s: min gap between attempts to read cached panel config
COMMAND_TIMEOUT = 20          # s: wait for the panel to confirm a bypass

SERVICE_BYPASS_ZONE = "bypass_zone"
SERVICE_READ_PANEL_CONFIG = "read_panel_config"
SERVICE_SET_ZONE_PARTITIONS = "set_zone_partitions"
SERVICE_SET_PARTITION_ENABLED = "set_partition_enabled"

ATTR_ZONE = "zone"
ATTR_BYPASS = "bypass"
ATTR_SESSION_ID = "session_id"
ATTR_PARTITION = "partition"
ATTR_CODE = "code"

CONF_INSTANT_STAY = "instant_stay"


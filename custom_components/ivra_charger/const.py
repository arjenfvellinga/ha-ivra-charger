"""Constants for the IVRA charger integration."""

from datetime import timedelta
import logging

DOMAIN = "ivra_charger"
LOGGER = logging.getLogger(__package__)

# Connect, read the live values and disconnect on this interval. The charger
# accepts one BLE connection at a time, so between polls the phone app can
# still connect.
UPDATE_INTERVAL = timedelta(minutes=1)

# Failed polls in a row during which the last values are kept. One more and the
# entities become unavailable (with a 1 minute interval: after ~4 minutes).
ALLOWED_FAILED_POLLS = 3

# The device information, settings and charge history change rarely. They are
# read again after this long, or straight away when the cycle count changes.
FULL_REFRESH_INTERVAL = timedelta(minutes=30)

# Number of history entries exposed in the "Cycles started" attributes.
HISTORY_ATTRIBUTE_LIMIT = 20

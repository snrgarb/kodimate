# -*- coding: utf-8 -*-
"""Icon rail control ids, shared by the Guide and the Catch-up browser so
neither module has to import the other."""

RAIL_LIVETV_ID = 601  # labelled "Guide"
RAIL_CATCHUP_ID = 602
RAIL_SETTINGS_ID = 603
RAIL_FAVOURITES_ID = 604
RAIL_IDS = (RAIL_LIVETV_ID, RAIL_CATCHUP_ID, RAIL_FAVOURITES_ID, RAIL_SETTINGS_ID)

# Set by the Catch-up browser on close when OK on Favourites sent the user
# back: the Guide then applies the Favourites filter.
DESTINATION_FAVOURITES = 'favourites'

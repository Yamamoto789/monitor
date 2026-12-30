"""Market-structure channels, split by where their data comes from.

``contracts``   records exchanged between adapters, builders and assembly
``catalog``     registered channels and the shared channel constructor
``us``          FINRA, CFTC and mechanical-snapshot channels
``korea``       KimPremium channels
``configured``  channels computed from licensed or user-supplied rows

``market_structure_service`` fetches, merges and publishes them.
"""

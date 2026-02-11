#!/usr/bin/env python
"""
Debug entry point for yaqd-synapse-plus daemon.
This mimics the console script entry point defined in pyproject.toml:
    yaqd-synapse-plus = "yaqd_synapse_plus._synapse_plus:SynapsePlus.main"
"""

if __name__ == "__main__":
    from yaqd_synapse_plus._synapse_plus import SynapsePlus
    SynapsePlus.main()

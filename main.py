"""Pennsieve processor entrypoint: mapper."""
import agent
from bids_shared.runtime import main
if __name__ == '__main__':
    raise SystemExit(main('mapper', agent))

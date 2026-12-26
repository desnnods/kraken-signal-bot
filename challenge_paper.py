"""Legacy compatibility entry point; implementation: atlas.execution.challenge."""
import sys
from atlas.execution import challenge as _implementation

if __name__ == "__main__":
    print(_implementation.json.dumps(_implementation.run_shadow(), indent=2))
else:
    sys.modules[__name__] = _implementation

import sys
import os

# Redirect execution to the new upgraded fleet_monitor package
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__))))
from fleet_monitor.main import main

if __name__ == "__main__":
    main()

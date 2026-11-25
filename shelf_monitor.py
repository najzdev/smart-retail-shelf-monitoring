"""Smart Retail Shelf Monitoring: real-time stock report, AI self-checkout and admin web portal.

Run:  python shelf_monitor.py [--source 0|picam|video.mp4] [--imgsz 320 --skip 3]
Help: python shelf_monitor.py --help
"""

import sys

from smartretail.app import main

if __name__ == "__main__":
    sys.exit(main())

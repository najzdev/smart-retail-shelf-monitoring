"""Entry point: wires the camera, detector, storage, admin portal and desktop app together."""

import argparse
import getpass
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

from . import PROJECT, __version__

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logging.getLogger("werkzeug").setLevel(logging.WARNING)
logger = logging.getLogger("smartretail")


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="shelf_monitor.py", description=f"{PROJECT['name']} v{__version__}")
    p.add_argument("--source", "--video", dest="source", default="0",
                   help="Camera index (0, 1...), 'picam' for the Raspberry Pi camera module, or a video file (default: 0)")
    p.add_argument("--model", default="yolov8n.pt", help="YOLOv8 weights (default: yolov8n.pt)")
    p.add_argument("--threshold", type=int, default=3, help="Count at or below which stock is low (default: 3)")
    p.add_argument("--imgsz", type=int, default=640, help="Model input size; 320 on a Raspberry Pi (default: 640)")
    p.add_argument("--skip", type=int, default=1, help="Run detection every N frames; 3 on a Raspberry Pi (default: 1)")
    p.add_argument("--prices", default="prices.json", help="Price list for the self-checkout (default: prices.json)")
    p.add_argument("--data-dir", default="data", help="Folder for the database, receipts and settings (default: data)")
    p.add_argument("--portal-port", type=int, default=8080, help="Admin web portal port (default: 8080)")
    p.add_argument("--portal-host", default="0.0.0.0", help="Interface for the portal (default: all, i.e. the LAN)")
    p.add_argument("--no-portal", action="store_true", help="Do not start the admin web portal")
    p.add_argument("--set-password", action="store_true", help="Set the admin portal password, then exit")
    p.add_argument("--set-pin", action="store_true", help="Set the staff PIN used at the checkout, then exit")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    from .config import Config
    config = Config(data_dir)

    if args.set_password or args.set_pin:
        try:
            if args.set_password:
                pw = getpass.getpass("New admin password (8+ characters): ")
                if pw != getpass.getpass("Repeat it: "):
                    raise ValueError("The passwords do not match.")
                config.set_admin_password(pw)
                print("Admin password saved.")
            if args.set_pin:
                pin = getpass.getpass("New staff PIN (4 to 8 digits): ")
                config.set_staff_pin(pin)
                print("Staff PIN saved.")
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        return 0

    if config.new_secrets:
        print("\n" + "=" * 62)
        print(" FIRST START: write these down, they are shown only once")
        for k, v in config.new_secrets.items():
            print(f"   {k:<16} {v}")
        print(" Change them later with --set-password / --set-pin")
        print(" or in the admin portal (Settings).")
        print("=" * 62 + "\n")

    if not args.source.isdigit() and args.source != "picam" and not Path(args.source).exists():
        logger.error("Video file not found: %s", args.source)
        return 1

    from .camera import open_source
    from .catalog import Catalog
    from .state import LiveState
    from .store import Store
    from .vision import Detector

    try:
        logger.info("Loading YOLOv8 model from %s", args.model)
        detector = Detector(args.model, args.imgsz, args.skip)
        cap, live, source_desc = open_source(args.source)
    except Exception:
        logger.exception("Failed to start")
        return 1

    ctx = SimpleNamespace(args=args, config=config, catalog=Catalog(Path(args.prices), detector.names),
                          store=Store(data_dir / "smart_retail.db"), state=LiveState(), detector=detector,
                          cap=cap, live=live, source_desc=source_desc, portal_urls=[])
    ctx.state.update(source=source_desc)
    ctx.store.audit("system", "start", f"{source_desc}, {args.model} @ {args.imgsz}px, skip {args.skip}")

    if not args.no_portal:
        from .web import portal_urls, start_portal
        try:
            start_portal(ctx, args.portal_host, args.portal_port)
            ctx.portal_urls = portal_urls(args.portal_port)
        except OSError as e:
            logger.error("Admin portal not started (port %s): %s", args.portal_port, e)

    from .ui import App
    App(ctx).run()
    ctx.store.audit("system", "stop", "")
    return 0


if __name__ == "__main__":
    sys.exit(main())

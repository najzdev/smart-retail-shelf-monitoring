"""Local admin portal (Flask), reachable from any phone or computer on the same network.

http://<pi-address>:8080  ->  password login  ->  live view, stock, sales history, prices, audit log, settings.
Runs in a background thread next to the desktop app; it never touches Tkinter directly.
"""

import logging
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta
from functools import wraps
from html import escape
from pathlib import Path

from flask import (Flask, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.serving import make_server

from . import PROJECT, __version__
from .checkout import format_receipt

logger = logging.getLogger(__name__)
MAX_FAILS, LOCK_SECONDS = 5, 300
PALETTE = ["#015FD8", "#2DA44E", "#E8A33D", "#8250DF", "#D64545", "#1B9AAA"]


def lan_addresses() -> list[str]:
    """Best-effort list of this machine's LAN IPv4 addresses (no packet is sent)."""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return ips or ["127.0.0.1"]


def portal_urls(port: int) -> list[str]:
    urls = [f"http://{ip}:{port}" for ip in lan_addresses()]
    urls.append(f"http://{socket.gethostname()}.local:{port}")
    return urls


def create_app(ctx) -> Flask:
    """ctx: object with .config .catalog .store .state .args"""
    app = Flask(__name__)
    app.secret_key = ctx.config.get("secret_key")
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    fails: dict[str, list] = {}  # ip -> [count, locked_until]

    @app.context_processor
    def inject():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return {"project": PROJECT, "version": __version__, "store_name": ctx.config.get("store_name"),
                "csrf": session["csrf"], "money": ctx.catalog.money, "now": datetime.now()}

    def login_required(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if not session.get("admin"):
                return redirect(url_for("login", next=request.path))
            return view(*a, **kw)
        return wrapped

    @app.before_request
    def csrf_protect():
        if request.method == "POST" and request.endpoint != "login":
            if request.form.get("csrf") != session.get("csrf"):
                abort(400, "Invalid form token, reload the page and try again.")

    @app.after_request
    def headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    # ---------------------------------------------------------------- auth
    @app.route("/login", methods=["GET", "POST"])
    def login():
        ip = request.remote_addr or "?"
        rec = fails.setdefault(ip, [0, 0.0])
        if request.method == "POST":
            if time.time() < rec[1]:
                flash(f"Too many attempts. Try again in {int(rec[1] - time.time())} s.", "error")
            elif ctx.config.check_admin(request.form.get("password", "")):
                fails.pop(ip, None)
                session.clear()
                session.permanent = True
                session["admin"] = True
                ctx.store.audit(f"admin@{ip}", "login", "web portal")
                nxt = request.args.get("next", "/")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
            else:
                rec[0] += 1
                ctx.store.audit(f"?@{ip}", "login_failed", f"attempt {rec[0]}")
                if rec[0] >= MAX_FAILS:
                    rec[0], rec[1] = 0, time.time() + LOCK_SECONDS
                    ctx.store.audit(f"?@{ip}", "login_locked", f"{LOCK_SECONDS} s")
                    flash(f"Too many attempts. Locked for {LOCK_SECONDS // 60} minutes.", "error")
                else:
                    flash("Wrong password.", "error")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    # ---------------------------------------------------------------- live
    @app.route("/")
    @login_required
    def dashboard():
        return render_template("dashboard.html", summary=ctx.store.summary(), urls=portal_urls(ctx.args.portal_port))

    @app.route("/api/status")
    @login_required
    def api_status():
        snap = ctx.state.snapshot()
        snap["summary"] = ctx.store.summary()
        snap["currency"] = ctx.catalog.currency
        return jsonify(snap)

    @app.route("/stream")
    @login_required
    def stream():
        def frames():
            with ctx.state.lock:
                ctx.state.viewers += 1
            try:
                last = -1
                end = time.time() + 3600  # one hour max per connection
                while time.time() < end:
                    jpg, fid = ctx.state.jpeg()
                    if jpg and fid != last:
                        last = fid
                        yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpg + b"\r\n"
                    time.sleep(0.04)
            finally:
                with ctx.state.lock:
                    ctx.state.viewers -= 1
        return Response(frames(), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store"})

    # ---------------------------------------------------------------- sales
    @app.route("/sales")
    @login_required
    def sales():
        day_from = request.args.get("from") or (datetime.now().date() - timedelta(days=6)).isoformat()
        day_to = request.args.get("to") or datetime.now().date().isoformat()
        rows = ctx.store.sales(day_from, day_to)
        return render_template("sales.html", rows=rows, day_from=day_from, day_to=day_to,
                               total=sum(r["total"] for r in rows), chain=ctx.store.verify_chain(),
                               chart=bar_chart_svg(ctx.store.daily_revenue(7), ctx.catalog.currency))

    @app.route("/sales/<number>")
    @login_required
    def sale(number):
        s = ctx.store.sale(number)
        if not s:
            abort(404)
        return render_template("sale.html", sale=s, returnable=ctx.store.returnable(number),
                               receipt=format_receipt(s, ctx.config.get("store_name"), ctx.catalog.money))

    @app.route("/sales/<number>/refund", methods=["POST"])
    @login_required
    def refund(number):
        q = {}
        for line in ctx.store.returnable(number):
            raw = request.form.get(f"qty__{line['label']}", "0").strip() or "0"
            q[line["label"]] = int(raw) if raw.isdigit() else 0
        method = "card" if request.form.get("method") == "card" else "cash"
        try:
            r = ctx.store.add_refund(number, q, method)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("sale", number=number))
        receipts = Path(ctx.args.data_dir) / "receipts"
        receipts.mkdir(parents=True, exist_ok=True)
        (receipts / f"{r['number']}.txt").write_text(format_receipt(r, ctx.config.get("store_name"), ctx.catalog.money) + "\n")
        ctx.store.audit(f"admin@{request.remote_addr}", "refund", f"{r['number']} for {number}: {ctx.catalog.money(-r['total'])} {method}")
        flash(f"Refund {r['number']} saved: give {ctx.catalog.money(-r['total'])} back {'in cash' if method == 'cash' else 'to the card'}.", "ok")
        return redirect(url_for("sale", number=r["number"]))

    @app.route("/sales.csv")
    @login_required
    def sales_csv():
        day_from, day_to = request.args.get("from"), request.args.get("to")
        ctx.store.audit("admin@web", "export_csv", f"{day_from} to {day_to}")
        return Response(ctx.store.sales_csv(day_from, day_to), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=sales_{day_from}_{day_to}.csv"})

    # ---------------------------------------------------------------- stock
    @app.route("/stock")
    @login_required
    def stock():
        hours = request.args.get("hours", "24")
        hours = int(hours) if hours in {"1", "6", "24", "168"} else 24
        series = ctx.store.stock_history(hours)
        sellable = {k: v for k, v in series.items() if ctx.catalog.sellable(k)}
        events = [a for a in ctx.store.audit_log(500) if a["action"] in ("low_stock", "out_of_stock", "restocked", "stock_set")][:30]
        seen = ctx.state.snapshot()["counts"]
        book = ctx.store.book_stock()
        levels = []
        for item in ctx.catalog.items():
            if item["price"] is None:
                continue
            b = book.get(item["label"])
            count = seen.get(item["label"], 0)
            levels.append({"label": item["label"], "name": item["name"], "seen": count, "book": b,
                           "missing": max(0, b["expected"] - count) if b else 0})
        levels.sort(key=lambda x: (x["book"] is None, -x["missing"], x["name"]))
        return render_template("stock.html", hours=hours, chart=line_chart_svg(sellable, ctx.catalog.name),
                               events=events, levels=levels)

    @app.route("/stock/levels", methods=["POST"])
    @login_required
    def stock_levels():
        changed = []
        book = ctx.store.book_stock()
        for item in ctx.catalog.items():
            if item["price"] is None:
                continue
            raw = (request.form.get(f"level__{item['label']}") or "").strip()
            current = book.get(item["label"], {}).get("expected")
            if raw == "" and current is not None and request.form.get(f"clear__{item['label']}") == "on":
                ctx.store.set_inventory(item["label"], None)
                changed.append(f"{item['name']}: not tracked")
            elif raw.isdigit() and int(raw) != current:
                ctx.store.set_inventory(item["label"], int(raw))
                changed.append(f"{item['name']}: {raw}")
        if changed:
            ctx.store.audit(f"admin@{request.remote_addr}", "stock_set", "; ".join(changed)[:900])
            flash(f"Stock updated for {len(changed)} product(s).", "ok")
        else:
            flash("Nothing changed.", "ok")
        return redirect(url_for("stock"))

    # ---------------------------------------------------------------- prices
    @app.route("/prices", methods=["GET", "POST"])
    @login_required
    def prices():
        if request.method == "POST":
            changes, log = {}, []
            for item in ctx.catalog.items():
                label = item["label"]
                name = (request.form.get(f"name__{label}") or item["name"]).strip()[:40]
                raw = (request.form.get(f"price__{label}") or "").strip().replace(",", ".")
                sold = request.form.get(f"sell__{label}") == "on"
                try:
                    price = round(float(raw), 2) if sold and raw else None
                    if price is not None and price < 0:
                        raise ValueError
                except ValueError:
                    flash(f"Invalid price for {label}: {escape(raw)}", "error")
                    return redirect(url_for("prices"))
                if price != item["price"] or name != item["name"]:
                    changes[label] = {"name": name, "price": price}
                    log.append(f"{label}: {item['price']} -> {price}")
            if changes:
                ctx.catalog.update(changes)
                ctx.store.audit("admin@web", "prices_changed", "; ".join(log)[:900])
                flash(f"Saved {len(changes)} change(s).", "ok")
            else:
                flash("Nothing changed.", "ok")
            return redirect(url_for("prices"))
        return render_template("prices.html", items=ctx.catalog.items(), currency=ctx.catalog.currency)

    # ---------------------------------------------------------------- audit & settings
    @app.route("/audit")
    @login_required
    def audit():
        return render_template("audit.html", rows=ctx.store.audit_log(300))

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        if request.method == "POST":
            what = request.form.get("what")
            try:
                if what == "password":
                    if not ctx.config.check_admin(request.form.get("current", "")):
                        raise ValueError("The current password is wrong.")
                    if request.form.get("new") != request.form.get("confirm"):
                        raise ValueError("The two new passwords do not match.")
                    ctx.config.set_admin_password(request.form.get("new", ""))
                    ctx.store.audit("admin@web", "password_changed", "")
                    flash("Admin password changed.", "ok")
                elif what == "pin":
                    ctx.config.set_staff_pin(request.form.get("pin", ""))
                    ctx.store.audit("admin@web", "pin_changed", "")
                    flash("Staff PIN changed.", "ok")
            except ValueError as e:
                flash(str(e), "error")
            return redirect(url_for("settings"))
        return render_template("settings.html", urls=portal_urls(ctx.args.portal_port), args=ctx.args)

    @app.route("/about")
    @login_required
    def about():
        return render_template("about.html")

    return app


# ------------------------------------------------------------------ small SVG charts (no internet needed)
def bar_chart_svg(days: list[dict], currency: str, w=640, h=200) -> str:
    pad_l, pad_b, pad_t = 10, 28, 24
    top = max([d["revenue"] for d in days] + [1])
    bw = (w - pad_l * 2) / len(days)
    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="Revenue per day">']
    for i, d in enumerate(days):
        bh = (h - pad_b - pad_t) * d["revenue"] / top
        x = pad_l + i * bw + bw * 0.18
        y = h - pad_b - bh
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw * 0.64:.1f}" height="{bh:.1f}" rx="4" fill="#015FD8"/>')
        if d["revenue"]:
            parts.append(f'<text x="{x + bw * 0.32:.1f}" y="{y - 6:.1f}" text-anchor="middle" class="lbl">{d["revenue"]:.0f}</text>')
        parts.append(f'<text x="{x + bw * 0.32:.1f}" y="{h - 8}" text-anchor="middle" class="axis">{d["day"][5:]}</text>')
    parts.append(f'<text x="{w - 4}" y="14" text-anchor="end" class="axis">{escape(currency)} per day</text></svg>')
    return "".join(parts)


def line_chart_svg(series: dict, name_of, w=720, h=260) -> str:
    if not series:
        return '<p class="muted">No stock snapshots yet. They are saved every 30 seconds while the app runs.</p>'
    top_labels = sorted(series, key=lambda k: -max(c for _, c in series[k]))[:6]
    times = sorted({t for k in top_labels for t, _ in series[k]})
    t0, t1 = datetime.fromisoformat(times[0]), datetime.fromisoformat(times[-1])
    span = max((t1 - t0).total_seconds(), 1)
    ymax = max(max(c for _, c in series[k]) for k in top_labels) + 1
    pl, pr, pt, pb = 34, 12, 14, 26
    X = lambda t: pl + (w - pl - pr) * (datetime.fromisoformat(t) - t0).total_seconds() / span
    Y = lambda c: h - pb - (h - pt - pb) * c / ymax
    parts = [f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="Stock over time">']
    for g in range(0, ymax + 1, max(1, ymax // 4)):
        parts.append(f'<line x1="{pl}" x2="{w - pr}" y1="{Y(g):.1f}" y2="{Y(g):.1f}" class="grid"/>'
                     f'<text x="{pl - 6}" y="{Y(g) + 4:.1f}" text-anchor="end" class="axis">{g}</text>')
    for tick in (t0, t0 + (t1 - t0) / 2, t1):
        parts.append(f'<text x="{X(tick.isoformat(timespec="seconds")):.1f}" y="{h - 6}" text-anchor="middle" class="axis">{tick:%H:%M}</text>')
    legend = []
    for i, k in enumerate(top_labels):
        color = PALETTE[i % len(PALETTE)]
        pts = " ".join(f"{X(t):.1f},{Y(c):.1f}" for t, c in series[k])
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2.2" stroke-linejoin="round"/>')
        legend.append(f'<span><i style="background:{color}"></i>{escape(name_of(k))}</span>')
    parts.append("</svg>")
    return "".join(parts) + f'<div class="legend">{"".join(legend)}</div>'


def start_portal(ctx, host: str, port: int):
    app = create_app(ctx)
    server = make_server(host, port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name="portal").start()
    logger.info("Admin portal running: %s", "  ".join(portal_urls(port)))
    return server

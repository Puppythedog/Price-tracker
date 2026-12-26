import os
import sys
import time
from datetime import datetime
from pathlib import Path
import requests

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

from main import DB_PATH, NeweggCatalogClient, PriceDatabase  # noqa: E402

BLYNK_BASE = "https://blynk.cloud/external/api"
DEFAULT_TOKEN = "mirErt7JyMRQS1153X0YuxyrJVgTjVGS"
DEFAULT_VPIN = "V3"
INTERVAL_SECONDS = 6 * 60 * 60  # 6 tiếng


def read_blynk_token() -> str:
    env_token = os.environ.get("BLYNK_TOKEN", "").strip()
    if env_token:
        return env_token
    token_file = APP_DIR / "blynk_token.txt"
    if token_file.exists():
        val = token_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    return DEFAULT_TOKEN


def turn_on_blynk_buzzer(token: str, vpin: str) -> None:
    resp = requests.get(
        f"{BLYNK_BASE}/update",
        params={"token": token, vpin: 1},
        timeout=10,
    )
    resp.raise_for_status()


def run_once(token: str, vpin: str) -> None:
    now_log = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    db = PriceDatabase(DB_PATH)
    client = NeweggCatalogClient()
    triggered_any = False

    try:
        products = db.conn.execute(
            "SELECT * FROM products WHERE item_number IS NOT NULL AND item_number <> ''"
        ).fetchall()
        if not products:
            print(f"[{now_log}] Không có sản phẩm nào trong watchlist để quét.")
            return

        for product in products:
            pid = product["id"]
            name = product["name"]
            item_no = product["item_number"]
            try:
                found = client.get_product(name, item_no)
                if not found or found.get("price") is None:
                    print(f"[{now_log}] Bỏ qua {name}: không có giá hợp lệ.")
                    continue

                price = float(found["price"])
                db.update_product(pid, price, found.get("availability", "Not checked"))

                alerts = db.conn.execute(
                    "SELECT id, target_price FROM price_alerts WHERE product_id=? AND enabled=1",
                    (pid,),
                ).fetchall()

                reached = [
                    float(a["target_price"])
                    for a in alerts
                    if price <= float(a["target_price"])
                ]
                if reached:
                    for a in alerts:
                        if price <= float(a["target_price"]):
                            db.conn.execute(
                                "UPDATE price_alerts SET enabled=0 WHERE id=?",
                                (a["id"],),
                            )
                    triggered_any = True
                    targets_str = ", ".join(f"${t:,.2f}" for t in reached)
                    print(f"[{now_log}] ALERT: {name} = ${price:,.2f} (<= {targets_str})")
                else:
                    print(f"[{now_log}] OK: {name} = ${price:,.2f}")

                db.conn.commit()
            except Exception as exc:
                print(f"[{now_log}] Lỗi quét {name}: {exc}")

        if triggered_any and token:
            try:
                turn_on_blynk_buzzer(token, vpin)
                print(f"[{now_log}] Đã gửi thông báo ")
            except Exception as blynk_exc:
                print(f"[{now_log}] Lỗi gửi thông báo: {blynk_exc}")
    finally:
        db.close()


def main() -> None:
    token = read_blynk_token()
    vpin = os.environ.get("BLYNK_VPIN", DEFAULT_VPIN).strip() or DEFAULT_VPIN

    print(
        f"Tắt terminal hoặc Ctrl+C để dừng quét."
    )
    try:
        while True:
            run_once(token, vpin)
            next_time = datetime.now().astimezone().fromtimestamp(
                time.time() + INTERVAL_SECONDS
            ).strftime("%Y-%m-%d %H:%M:%S")
            print(f"Lần quét tiếp theo: {next_time}")
            time.sleep(INTERVAL_SECONDS)
    except KeyboardInterrupt:
        print("\nĐã dừng worker.")


if __name__ == "__main__":
    main()
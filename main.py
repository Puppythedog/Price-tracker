import json
import re
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
import hashlib
from pathlib import Path
from urllib.parse import quote, urlparse, parse_qs, unquote
from html.parser import HTMLParser
from html import unescape

import requests
from PySide6.QtCore import QFile, Qt, QObject, QUrl, QSettings, QThread, Signal, QPointF
from PySide6.QtGui import QDesktopServices, QColor, QAction, QPainter, QPen, QFont, QPixmap
from PySide6.QtUiTools import QUiLoader
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QHeaderView, QWidget,
    QComboBox, QDoubleSpinBox, QCheckBox, QMenu, QLineEdit
)

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "pc_prices.db"
CATEGORIES = ["GPU", "CPU", "Memory", "SSD", "Motherboard", "Other"]
CATEGORY_MAP = {
    "Graphics cards": "GPU", "Processors": "CPU", "Memory": "Memory",
    "Storage": "SSD", "Motherboards": "Motherboard", "All categories": "Other"
}

VN_TZ = timezone(timedelta(hours=7))


def format_timestamp_utc7(iso_str):
    """Chuyển chuỗi ISO thành dạng gọn: 25/12/2026 15:53 (UTC+7)."""
    if not iso_str:
        return "Not checked"
    try:
        dt = datetime.fromisoformat(str(iso_str))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=VN_TZ)
        else:
            dt = dt.astimezone(VN_TZ)
        return dt.strftime("%d/%m/%Y %H:%M (UTC+7)")
    except ValueError:
        return str(iso_str)


class PriceTrendChart(QWidget):
    """Small dependency-free chart for public and locally observed prices."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(115)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().verticalPolicy())
        self.external = []
        self.local = []
        self.message = "Select a component to view its price history"
        self.dark = True
        self.setMouseTracking(True)
        self._hover_point = None
        self._rendered_points = []

    def set_data(self, external, local, message=None, dark=True):
        self.external, self.local = external or [], local or []
        self.message = message or ""
        self.dark = dark
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        bg = QColor("#0b1425" if self.dark else "#f8fafc")
        fg = QColor("#cbd5e1" if self.dark else "#334155")
        grid = QColor("#334155" if self.dark else "#dbe3ee")
        p.fillRect(self.rect(), bg)
        rect = self.rect().adjusted(58, 12, -18, -28)
        all_points = [(d, v) for d, v in self.external + self.local if v is not None]
        if not all_points:
            p.setPen(fg)
            p.drawText(self.rect().adjusted(12, 8, -12, -8), Qt.AlignCenter | Qt.TextWordWrap,
                       self.message or "Historical data unavailable")
            return
        values = [float(v) for _, v in all_points]
        lo, hi = min(values), max(values)
        if hi == lo:
            lo, hi = max(0, lo * .95), hi * 1.05 if hi else 1
        pad = (hi - lo) * .12
        lo, hi = max(0, lo-pad), hi+pad
        all_points.sort(key=lambda z: str(z[0]))
        dates = [str(d) for d, _ in all_points]

        def _to_ts(d):
            try:
                dt = datetime.fromisoformat(str(d))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=VN_TZ)
                return dt.timestamp()
            except Exception:
                return None

        ts_vals = [_to_ts(d) for d in dates]
        valid_ts = [t for t in ts_vals if t is not None]
        if valid_ts:
            xmin, xmax = min(valid_ts), max(valid_ts)
        else:
            xmin, xmax = 0.0, 1.0
        if xmax == xmin:
            xmax = xmin + 1.0

        def xy(d, v):
            t = _to_ts(d)
            x = xmin if t is None else t
            if valid_ts and min(valid_ts) == max(valid_ts):
                px = rect.center().x()
            else:
                px = rect.left() + (x - xmin) / (xmax - xmin) * rect.width()
            return QPointF(
                px,
                rect.bottom() - (float(v) - lo) / (hi - lo) * rect.height()
            )
        p.setFont(QFont("Arial", 8))
        for i in range(5):
            y = rect.bottom() - i*rect.height()/4
            val = lo + i*(hi-lo)/4
            p.setPen(QPen(grid, 1, Qt.DotLine)); p.drawLine(rect.left(), int(y), rect.right(), int(y))
            p.setPen(fg); p.drawText(2, int(y)+4, f"${val:,.0f}")
        for series, color, width in ((self.external, QColor("#38bdf8"), 2.2), (self.local, QColor("#f59e0b"), 2.0)):
            pts = [(d, v) for d, v in series if v is not None]
            pts.sort(key=lambda z: z[0])
            if len(pts) >= 2:
                p.setPen(QPen(color, width)); path = [xy(d, v) for d, v in pts]
                for a, b in zip(path, path[1:]): p.drawLine(a, b)
            p.setPen(QPen(color, 5))
            for d, v in pts: p.drawPoint(xy(d, v))

        def _fmt_label(d):
            try:
                dt = datetime.fromisoformat(str(d))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=VN_TZ)
                else:
                    dt = dt.astimezone(VN_TZ)
                return dt.strftime("%d/%m/%Y")
            except Exception:
                return str(d)[:10]
        p.setPen(fg)
        p.drawText(rect.left(), self.height()-6, _fmt_label(dates[0]))
        if len(dates) > 1 and dates[-1] != dates[0]:
            p.drawText(rect.right()-110, self.height()-6, _fmt_label(dates[-1]))
        legend_y = 11
        if self.external:
            p.setPen(QPen(QColor("#38bdf8"), 3)); p.drawLine(rect.left()+8, legend_y, rect.left()+25, legend_y)
            p.setPen(fg); p.drawText(rect.left()+30, legend_y+4, "Pricify · USD")
        if self.local:
            x = rect.left()+145 if self.external else rect.left()+8
            p.setPen(QPen(QColor("#f59e0b"), 3)); p.drawLine(x, legend_y, x+17, legend_y)
            p.setPen(fg); p.drawText(x+22, legend_y+4, "App / Newegg")

        rendered = []
        for series_name, series, color in (
            ("Pricify", self.external, QColor("#38bdf8")),
            ("App / Newegg", self.local, QColor("#f59e0b")),
        ):
            for d, v in series:
                if v is not None:
                    pt = xy(d, v)
                    rendered.append((pt, str(d), float(v), series_name, color))
        self._rendered_points = rendered

        if self._hover_point is not None:
            pt, d_str, val, series_name, color = self._hover_point
            p.setPen(QPen(QColor("#ffffff" if self.dark else "#0f172a"), 2))
            p.setBrush(color)
            p.drawEllipse(pt, 5.5, 5.5)

            label = f"{_fmt_label(d_str)} · ${val:,.2f} ({series_name})"
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(label) + 16
            th = fm.height() + 8
            bx = int(pt.x() + 10)
            by = int(pt.y() - th - 6)
            if bx + tw > self.width() - 6:
                bx = int(pt.x() - tw - 10)
            if by < 4:
                by = int(pt.y() + 10)
            box_bg = QColor("#0f172a" if self.dark else "#ffffff")
            box_bd = QColor("#38bdf8" if series_name == "Pricify" else "#f59e0b")
            p.setPen(QPen(box_bd, 1.2))
            p.setBrush(box_bg)
            p.drawRoundedRect(bx, by, tw, th, 5, 5)
            p.setPen(QColor("#f8fafc" if self.dark else "#0f172a"))
            p.drawText(bx + 8, by + th - 6, label)
        p.end()

    def mouseMoveEvent(self, event):
        pos = event.position()
        best = None
        best_dist = 14.0
        for pt, d_str, val, series_name, color in self._rendered_points:
            dx = pt.x() - pos.x()
            dy = pt.y() - pos.y()
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= best_dist:
                best_dist = dist
                best = (pt, d_str, val, series_name, color)
        if best != self._hover_point:
            self._hover_point = best
            if best is not None:
                _, d_str, val, series_name, _ = best
                try:
                    dt = datetime.fromisoformat(d_str)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=VN_TZ)
                    else:
                        dt = dt.astimezone(VN_TZ)
                    date_lbl = dt.strftime("%d/%m/%Y")
                except Exception:
                    date_lbl = d_str[:10]
                self.setToolTip(f"{date_lbl} — ${val:,.2f} ({series_name})")
            else:
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_point is not None:
            self._hover_point = None
            self.setToolTip("")
            self.update()
        super().leaveEvent(event)


class PricifyHistoryWorker(QThread):
    finished_data = Signal(object, str)

    def __init__(self, product_name, category, parent=None):
        super().__init__(parent)
        self.product_name = product_name
        self.category = category

    @staticmethod
    def site_for(name, category):
        n = name.lower()
        if category == "GPU":
            return "rtx.live" if any(x in n for x in ("geforce", "nvidia", "rtx", "gtx")) else "vga.live"
        return {"CPU": "cpu.live", "Memory": "rams.live", "SSD": "ssd.live", "Motherboard": "motherboards.live"}.get(category, "")

    def run(self):
        n = self.product_name.lower()
        site = self.site_for(self.product_name, self.category)
        if self.category == "SSD" and any(x in n for x in ("hdd", "hard drive")):
            site = "hdd.live"
        if self.category == "Other":
            if any(x in n for x in ("power supply", "psu", " 80+", "80 plus")):
                site = "psu.live"
            elif any(x in n for x in ("pc case", "computer case", "mid tower", "full tower")):
                site = "pccase.live"
            elif "hard drive" in n or " hdd" in n:
                site = "hdd.live"
        if not site:
            self.finished_data.emit([], "Historical data unavailable · This component category is not covered by the free dataset.")
            return
        cache_dir = APP_DIR / "cache"
        cache_dir.mkdir(exist_ok=True)
        cache_file = cache_dir / ("pricify_" + hashlib.sha1((site + self.product_name).encode("utf-8")).hexdigest() + ".json")
        try:
            if cache_file.exists() and (datetime.now().timestamp() - cache_file.stat().st_mtime) < 86400:
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                self.finished_data.emit(cached.get("points", []), cached.get("message", "Pricify (pricify.ai) · cached public dataset"))
                return
            headers = {"User-Agent": "PC-Component-Price-Tracker/1.0"}
            api = "https://api.github.com/repos/pricify-ai/pc-hardware-prices/git/trees/main?recursive=1"
            tree = requests.get(api, headers=headers, timeout=18)
            tree.raise_for_status()
            paths = [x["path"] for x in tree.json().get("tree", [])
                     if x.get("type") == "blob" and x["path"].startswith("data/")
                     and x["path"].endswith(".json") and x["path"].endswith("/" + site + ".json")]
            paths.sort()
            paths = paths[-32:]
            cutoff = (datetime.now(VN_TZ) - timedelta(days=122)).strftime("%Y-%m-%d")

            def _core_model(text):
                patterns = [
                    r'((?:rtx|gtx)\s*\d{4}(?:\s*(?:ti|super))?)',
                    r'(rx\s*\d{4}(?:\s*(?:xtx|xt|gre))?)',
                    r'(ryzen\s+[3579]\s+\d{4}[a-z0-9]*)',
                    r'(core\s+(?:ultra\s+)?i?[3579][-\s]?\d{4,5}[a-z0-9]*)',
                ]
                for pat in patterns:
                    m = re.search(pat, text, re.I)
                    if m:
                        return " ".join(m.group(1).lower().split())
                return " ".join(text.lower().split()[:4])

            target_exact = " ".join(self.product_name.lower().split())
            target_core = _core_model(self.product_name)
            vram_match = re.search(r'\b(8|12|16|24|32)\s*gb\b', self.product_name, re.I)
            target_vram = vram_match.group(1) if vram_match else None

            points = {}
            for path in paths:
                url = "https://raw.githubusercontent.com/pricify-ai/pc-hardware-prices/main/" + path
                response = requests.get(url, headers=headers, timeout=12)
                response.raise_for_status()
                doc = response.json()
                for product in doc.get("products", []):
                    name = " ".join(str(product.get("name", "")).lower().split())
                    if name == target_exact:
                        matched = True
                    elif target_core and target_core in name:
                        if target_vram and re.search(r'\b(8|12|16|24|32)\s*gb\b', name):
                            matched = bool(re.search(rf'\b{target_vram}\s*gb\b', name))
                        else:
                            matched = True
                    else:
                        matched = False
                    if not matched:
                        continue
                    for day in product.get("daily", []):
                        d_str = str(day.get("date", ""))
                        value = day.get("low")
                        if value is not None and d_str >= cutoff:
                            val = float(value)
                            if d_str not in points or val < points[d_str]:
                                points[d_str] = val
            result = sorted(points.items())
            msg = ("Pricify (pricify.ai) · public weekly dataset · USD · US retail lowest in-stock price"
                   if result else "Historical data unavailable · No exact product-name match in the free public dataset.")
            cache_file.write_text(json.dumps({"points": result, "message": msg}, ensure_ascii=False), encoding="utf-8")
            self.finished_data.emit(result, msg)
        except Exception as exc:
            self.finished_data.emit([], f"Historical data unavailable · Could not load the public dataset ({exc}).")


class _DuckDuckGoResultsParser(HTMLParser):
    """Small stdlib parser for DuckDuckGo's HTML results page."""
    def __init__(self):
        super().__init__()
        self.results = []
        self.current = None
        self.capture = None
        self.result_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get('class', '').split()
        if tag == 'div' and self.current is None and 'result' in classes:
            self.current = {'url': '', 'title': '', 'description': ''}
            self.result_depth = 1
        elif tag == 'div' and self.current is not None:
            self.result_depth += 1
        elif self.current is not None and tag == 'a' and 'result__a' in classes:
            self.current['url'] = attrs.get('href', '')
            self.capture = 'title'
        elif self.current is not None and (
            'result__snippet' in classes or 'result__body' in classes
        ):
            self.capture = 'description'

    def handle_data(self, data):
        if self.current is not None and self.capture:
            self.current[self.capture] += data

    def handle_endtag(self, tag):
        if self.current is None:
            return
        if tag == 'a' and self.capture == 'title':
            self.capture = None
        if tag == 'div' and self.current is not None:
            self.result_depth -= 1
            if self.result_depth <= 0:
                if self.current.get('url') and self.current.get('title'):
                    self.results.append(self.current)
                self.current = None
                self.capture = None


class MSRPAutofillWorker(QThread):
    """Automatic MSRP lookup: Brave when configured, otherwise free DDG HTML search."""
    finished_data = Signal(int, object)

    def __init__(self, product_id, product_name, category, api_key='', parent=None):
        super().__init__(parent)
        self.product_id = product_id
        self.product_name = product_name
        self.category = category
        self.api_key = api_key

    @staticmethod
    def _official_domain(url, category):
        host = (urlparse(url).hostname or '').lower()
        domains = {
            'GPU': ('nvidia.com', 'amd.com', 'intel.com'),
            'CPU': ('amd.com', 'intel.com'),
            'Memory': ('corsair.com', 'crucial.com', 'kingston.com', 'samsung.com', 'gskill.com'),
            'SSD': ('samsung.com', 'wd.com', 'westerndigital.com', 'seagate.com', 'crucial.com', 'kingston.com'),
            'Motherboard': ('asus.com', 'msi.com', 'gigabyte.com', 'asrock.com'),
        }.get(category, ())
        return any(host == d or host.endswith('.' + d) for d in domains)

    @staticmethod
    def _extract_price(text):
        patterns = [
            r'(?:MSRP|manufacturer.s suggested retail price|launch price|starting at|starts at|SEP)\D{0,65}\$\s?([\d,]+(?:\.\d{1,2})?)',
            r'\$\s?([\d,]+(?:\.\d{1,2})?)\D{0,55}(?:MSRP|launch price|SEP|starting price)',
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.I)
            if match:
                try:
                    value = float(match.group(1).replace(',', ''))
                    if 10 <= value <= 20000:
                        return value
                except ValueError:
                    pass
        return None

    @staticmethod
    def _unwrap_url(url):
        if url.startswith('//'):
            url = 'https:' + url
        parsed = urlparse(url)
        if 'duckduckgo.com' in (parsed.hostname or ''):
            target = parse_qs(parsed.query).get('uddg', [''])[0]
            if target:
                return unquote(target)
        return url

    def _search_brave(self, query):
        response = requests.get(
            'https://api.search.brave.com/res/v1/web/search',
            headers={'Accept': 'application/json', 'X-Subscription-Token': self.api_key},
            params={'q': query, 'count': 10, 'search_lang': 'en', 'country': 'US'},
            timeout=25,
        )
        response.raise_for_status()
        return response.json().get('web', {}).get('results', [])

    def _search_free(self, query):
        response = requests.post(
            'https://html.duckduckgo.com/html/',
            data={'q': query},
            headers={'User-Agent': 'Mozilla/5.0 (compatible; PCComponentPriceTracker/1.0)'},
            timeout=25,
        )
        response.raise_for_status()
        parser = _DuckDuckGoResultsParser()
        parser.feed(response.text)
        results = []
        for item in parser.results:
            results.append({
                'url': self._unwrap_url(item['url']),
                'title': unescape(item['title']),
                'description': unescape(item['description']),
            })
        return results

    @staticmethod
    def _build_query(product_name):
        patterns = [
            r'((?:GeForce\s+)?(?:RTX|GTX)\s*\d{4}(?:\s*(?:Ti|SUPER|Super))?)',
            r'((?:Radeon\s+)?RX\s*\d{4}(?:\s*(?:XTX|XT|GRE))?)',
            r'(Ryzen\s+[3579]\s+\d{4}[A-Z0-9]*)',
            r'(Core\s+(?:Ultra\s+)?[i]?[3579][-\s]?\d{4,5}[A-Z0-9]*)',
        ]
        for pat in patterns:
            m = re.search(pat, product_name, re.I)
            if m:
                return f'{m.group(1).strip()} official MSRP launch price USD'
        short_name = " ".join(product_name.split()[:6])
        return f'{short_name} official MSRP launch price USD'

    def run(self):
        try:
            query = self._build_query(self.product_name)
            results = self._search_brave(query) if self.api_key else self._search_free(query)
            if not results:
                self.finished_data.emit(self.product_id, {
                    'launch_msrp': None, 'currency': 'USD', 'source_url': None,
                    'status': 'not_found',
                    'source_title': f'0 kết quả tìm kiếm cho "{query}" (có thể bị giới hạn truy cập).',
                })
                return
            candidates = []
            for result in results:
                url = self._unwrap_url(result.get('url', ''))
                if not self._official_domain(url, self.category):
                    continue
                title = result.get('title', '')
                description = result.get('description', '')
                price = self._extract_price(title + ' ' + description)
                if price is None:
                    continue
                candidates.append({
                    'launch_msrp': price, 'currency': 'USD', 'source_url': url,
                    'status': 'auto_candidate', 'source_title': title,
                })
            if candidates:
                self.finished_data.emit(self.product_id, candidates[0])
            else:
                self.finished_data.emit(self.product_id, {
                    'launch_msrp': None, 'currency': 'USD', 'source_url': None,
                    'status': 'not_found',
                    'source_title': f'Có {len(results)} kết quả nhưng không khớp tên miền hãng/mẫu MSRP cho "{query}".',
                })
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 'HTTP'
            self.finished_data.emit(self.product_id, {
                'launch_msrp': None, 'currency': 'USD', 'source_url': None,
                'status': 'error', 'source_title': f'Lỗi tìm kiếm ({code})',
            })
        except Exception as exc:
            self.finished_data.emit(self.product_id, {
                'launch_msrp': None, 'currency': 'USD', 'source_url': None,
                'status': 'error', 'source_title': str(exc)[:180],
            })


class PriceDatabase:
    """Local product watchlist and price history."""

    def __init__(self, path=DB_PATH):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                item_number TEXT,
                price REAL,
                availability TEXT DEFAULT 'Not checked',
                source TEXT DEFAULT 'Newegg',
                updated_at TEXT,
                product_url TEXT
            )
        """)
        existing = {row[1] for row in self.conn.execute("PRAGMA table_info(products)")}
        for column, definition in (
            ("product_url", "TEXT"),
            ("source", "TEXT DEFAULT 'Newegg'"),
            ("availability", "TEXT DEFAULT 'Not checked'"),
            ("launch_msrp", "REAL"),
            ("msrp_currency", "TEXT DEFAULT 'USD'"),
            ("msrp_source_url", "TEXT"),
            ("msrp_checked_at", "TEXT"),
            ("msrp_status", "TEXT DEFAULT 'pending'"),
        ):
            if column not in existing:
                self.conn.execute(f"ALTER TABLE products ADD COLUMN {column} {definition}")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                price REAL NOT NULL,
                checked_at TEXT NOT NULL,
                FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS price_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                target_price REAL NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
            )
        """)
        self.conn.commit()

    def all_products(self, keyword="", category="All categories"):
        sql = "SELECT * FROM products WHERE name LIKE ?"
        params = [f"%{keyword}%"]
        mapped = CATEGORY_MAP.get(category, category)
        if mapped != "Other" and category != "All categories":
            sql += " AND category = ?"
            params.append(mapped)
        sql += " ORDER BY name COLLATE NOCASE"
        return self.conn.execute(sql, params).fetchall()

    def add_product(self, name, category, item_number, price=None,
                    availability="Not checked", product_url=""):
        name = name.strip()
        item_number = (item_number or "").strip()
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        if item_number:
            existing = self.conn.execute(
                "SELECT id FROM products WHERE item_number=?", (item_number,)
            ).fetchone()
            if existing:
                self.conn.execute("""
                    UPDATE products SET name=?, category=?, product_url=? WHERE id=?
                """, (name, category, product_url, existing["id"]))
                product_id = existing["id"]
                if price is not None:
                    self.update_product(product_id, price, availability)
                else:
                    self.conn.commit()
                return product_id, False
        cur = self.conn.execute("""
            INSERT INTO products(name, category, item_number, price, availability,
                                 source, updated_at, product_url)
            VALUES (?, ?, ?, ?, ?, 'Newegg', ?, ?)
        """, (name, category, item_number or None, price, availability,
              now if price is not None else None, product_url))
        product_id = cur.lastrowid
        if price is not None:
            self.conn.execute(
                "INSERT INTO price_history(product_id, price, checked_at) VALUES (?, ?, ?)",
                (product_id, price, now)
            )
        self.conn.commit()
        return product_id, True

    def update_launch_msrp(self, product_id, result):
        checked_at = datetime.now().astimezone().isoformat(timespec="seconds")
        status = result.get("status", "not_found")
        if result.get("launch_msrp") is None and status in ("not_found", "error"):
            self.conn.execute(
                "UPDATE products SET msrp_checked_at=?, msrp_status=? WHERE id=?",
                (checked_at, status, product_id)
            )
        else:
            self.conn.execute("""
                UPDATE products SET launch_msrp=?, msrp_currency=?, msrp_source_url=?,
                    msrp_checked_at=?, msrp_status=? WHERE id=?
            """, (result.get("launch_msrp"), result.get("currency", "USD"),
                  result.get("source_url"), checked_at, status, product_id))
        self.conn.commit()

    def update_product(self, product_id, price, availability):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        old = self.conn.execute(
            "SELECT price FROM products WHERE id=?", (product_id,)
        ).fetchone()
        self.conn.execute("""
            UPDATE products SET price=?, availability=?, updated_at=?, source='Newegg'
            WHERE id=?
        """, (price, availability, now, product_id))
        if price is not None and (old is None or old["price"] != price):
            self.conn.execute(
                "INSERT INTO price_history(product_id, price, checked_at) VALUES (?, ?, ?)",
                (product_id, price, now)
            )
        self.conn.commit()

    def delete_product(self, product_id):
        """Delete a product and every row in tables that reference it."""
        try:
            self.conn.execute("BEGIN")
            tables = self.conn.execute("""
                SELECT name FROM sqlite_master
                WHERE type='table' AND name NOT LIKE 'sqlite_%'
            """).fetchall()
            for (table_name,) in tables:
                if table_name == "products":
                    continue
                escaped_table = table_name.replace('"', '""')
                foreign_keys = self.conn.execute(
                    f'PRAGMA foreign_key_list("{escaped_table}")'
                ).fetchall()
                for fk in foreign_keys:
                    referenced_table = fk[2]
                    child_column = fk[3]
                    if referenced_table == "products":
                        escaped_column = child_column.replace('"', '""')
                        self.conn.execute(
                            f'DELETE FROM "{escaped_table}" WHERE "{escaped_column}"=?',
                            (product_id,)
                        )
            self.conn.execute("DELETE FROM products WHERE id=?", (product_id,))
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def add_alert(self, product_id, target_price):
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        self.conn.execute(
            "INSERT INTO price_alerts(product_id,target_price,created_at) VALUES(?,?,?)",
            (product_id, target_price, now)
        )
        self.conn.commit()

    def all_alerts(self):
        return self.conn.execute("""
            SELECT a.id, a.product_id, a.target_price, a.enabled, a.created_at,
                   p.name, p.price
            FROM price_alerts a JOIN products p ON p.id=a.product_id
            ORDER BY a.enabled DESC, a.created_at DESC
        """).fetchall()

    def active_alerts(self):
        return self.conn.execute("""
            SELECT a.id, a.product_id, a.target_price, p.name, p.price
            FROM price_alerts a JOIN products p ON p.id=a.product_id
            WHERE a.enabled=1 ORDER BY a.created_at DESC
        """).fetchall()

    def delete_alert(self, alert_id):
        self.conn.execute("DELETE FROM price_alerts WHERE id=?", (alert_id,))
        self.conn.commit()

    def close(self):
        self.conn.close()


class NeweggCatalogClient:
    """Newegg product-search MCP endpoint (not the seller Marketplace API)."""
    ENDPOINT = "https://apis.newegg.com/ex-mcp/endpoint/product-search"

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-skill": "newegg-product-search",
            "User-Agent": "PC-Component-Price-Monitor/1.0"
        })
        self._search_tool = None
        self._search_schema = None

    def _rpc(self, method, params=None, request_id=1):
        body = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            body["params"] = params
        response = self.session.post(self.ENDPOINT, json=body, timeout=35)
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as exc:
            preview = response.text[:500]
            raise RuntimeError(f"Newegg không trả về JSON hợp lệ: {preview}") from exc
        if payload.get("error"):
            err = payload["error"]
            raise RuntimeError(err.get("message", str(err)))
        return payload

    def _discover_search_tool(self):
        payload = self._rpc("tools/list", request_id=0)
        result = payload.get("result", {})
        tools = result.get("tools", []) if isinstance(result, dict) else []
        if not tools:
            raise RuntimeError(
                "Newegg tools/list không trả về danh sách công cụ. "
                f"Phản hồi: {json.dumps(payload, ensure_ascii=False)[:900]}"
            )
        candidates = []
        for tool in tools:
            name = str(tool.get("name", ""))
            description = str(tool.get("description", ""))
            haystack = (name + " " + description).lower()
            if name == "searchPost":
                candidates.insert(0, tool)
            elif "search" in haystack and any(k in haystack for k in ("product", "newegg", "catalog")):
                candidates.append(tool)
        if not candidates:
            available = ", ".join(str(t.get("name", "?")) for t in tools)
            raise RuntimeError(
                "Máy chủ Newegg không công bố công cụ tìm kiếm sản phẩm. "
                f"Các công cụ hiện có: {available}"
            )
        chosen = candidates[0]
        self._search_tool = chosen["name"]
        self._search_schema = chosen.get("inputSchema", {}) or {}
        return self._search_tool

    def _search_arguments(self, query, page, order):
        schema = self._search_schema or {}
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        args = {}
        query_key = "query" if "query" in properties or not properties else None
        if query_key is None:
            for key in properties:
                if key.lower() in ("q", "keyword", "searchterm", "search_term"):
                    query_key = key
                    break
        if query_key is None:
            query_key = "query"
        args[query_key] = query.strip()
        if not properties or "page" in properties:
            args["page"] = page
        if not properties or "order" in properties:
            args["order"] = order
        return args

    @staticmethod
    def _decode_content(payload):
        structured = payload.get("result", {}).get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = payload.get("result", {}).get("content", [])
        for block in content:
            text = block.get("text", "") if isinstance(block, dict) else ""
            if not text:
                continue
            candidates = [text.strip()]
            start, end = text.find("{"), text.rfind("}")
            if start >= 0 and end > start:
                candidates.append(text[start:end + 1])
            for candidate in candidates:
                try:
                    decoded = json.loads(candidate)
                    if isinstance(decoded, dict):
                        return decoded
                except json.JSONDecodeError:
                    continue
        if "error" in payload:
            error = payload["error"]
            raise RuntimeError(error.get("message", str(error)))
        raise RuntimeError("Newegg trả về dữ liệu không đúng định dạng mà ứng dụng nhận diện được.")

    @staticmethod
    def _find_products(data):
        if isinstance(data, dict):
            if isinstance(data.get("products"), list):
                return data
            for value in data.values():
                found = NeweggCatalogClient._find_products(value)
                if found is not None:
                    return found
        elif isinstance(data, list):
            for value in data:
                found = NeweggCatalogClient._find_products(value)
                if found is not None:
                    return found
        return None

    @staticmethod
    def _price_number(price_text):
        if price_text is None:
            return None
        if isinstance(price_text, (int, float)):
            return float(price_text)
        match = re.search(r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)", str(price_text))
        if not match:
            return None
        try:
            return float(match.group(1).replace(",", ""))
        except ValueError:
            return None

    @staticmethod
    def _first_scalar(mapping, keys):
        if not isinstance(mapping, dict):
            return None
        for key in keys:
            value = mapping.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                return value
        return None

    @classmethod
    def _extract_price_text(cls, raw, price_info):
        keys = (
            "FinalPrice", "finalPrice", "CurrentPriceText", "currentPriceText",
            "CurrentPrice", "currentPrice", "priceText", "PriceText",
            "SellingPrice", "sellingPrice", "price"
        )
        value = cls._first_scalar(price_info, keys)
        if value is None:
            value = cls._first_scalar(raw, keys)
        if value is None:
            value = cls._first_scalar(raw, ("UnitCost", "unitCost"))
        if value is None:
            return ""
        text = str(value).strip()
        return text if text else ""

    @staticmethod
    def _extract_availability(raw):
        keys = ("Availability", "availability", "StockStatus", "stockStatus",
                "InStock", "inStock", "IsInStock", "isInStock", "Stock", "stock")
        for key in keys:
            value = raw.get(key) if isinstance(raw, dict) else None
            if value is None or value == "":
                continue
            if isinstance(value, bool):
                return "In stock" if value else "Out of stock"
            if isinstance(value, (str, int, float)):
                return str(value)
            if isinstance(value, dict):
                nested = NeweggCatalogClient._first_scalar(
                    value, ("status", "Status", "message", "Message", "text", "Text")
                )
                if nested is not None:
                    return str(nested)
        return "Not provided by search result"

    def search(self, query, page=1, order=8):
        if not self._search_tool:
            self._discover_search_tool()
        arguments = self._search_arguments(query, page, order)
        payload = self._rpc("tools/call", {
            "name": self._search_tool,
            "arguments": arguments
        })
        try:
            data = self._decode_content(payload)
        except RuntimeError as exc:
            message = str(exc)
            if "unknown tool" in message.lower() or "tool not found" in message.lower():
                self._search_tool = None
                self._search_schema = None
                self._discover_search_tool()
                payload = self._rpc("tools/call", {
                    "name": self._search_tool,
                    "arguments": self._search_arguments(query, page, order)
                })
                data = self._decode_content(payload)
            else:
                raise
        try:
            debug_path = APP_DIR / "newegg_last_response.json"
            debug_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass

        page_data = self._find_products(data)
        if page_data is None:
            raise RuntimeError("Không tìm thấy danh sách sản phẩm trong phản hồi Newegg.")

        products = []
        for raw in page_data.get("products", []):
            if not isinstance(raw, dict):
                continue
            price_info = raw.get("Price") or raw.get("price") or {}
            if not isinstance(price_info, dict):
                price_info = {}
            item_number = str(raw.get("ItemNumber") or raw.get("itemNumber") or "").strip()
            title = raw.get("WebDescription") or raw.get("title") or raw.get("Title") or "Unnamed product"
            price_text = self._extract_price_text(raw, price_info)
            stock = self._extract_availability(raw)
            product_url = f"https://www.newegg.com/p/{item_number}" if item_number else ""
            products.append({
                "name": str(title), "item_number": item_number,
                "price_text": str(price_text), "price": self._price_number(price_text),
                "rating": price_info.get("RatingOneDecimal", raw.get("rating", "—")),
                "reviews": price_info.get("HumanRating", raw.get("reviews", "—")),
                "availability": str(stock), "url": product_url,
                "refurbished": bool(raw.get("IsRefurbished", False)),
                "original_price": price_info.get("OriginalPriceText", "")
            })
        return {
            "products": products,
            "page": page_data.get("page", page),
            "total_pages": page_data.get("totalPage", 1),
            "total": page_data.get("total", len(products))
        }

    def get_product(self, name, item_number):
        result = self.search(item_number or name)
        for product in result["products"]:
            if item_number and product["item_number"].lower() == item_number.lower():
                return product
        if item_number:
            result = self.search(name)
            for product in result["products"]:
                if product["item_number"].lower() == item_number.lower():
                    return product
        return None


class SearchResultsDialog(QDialog):
    def __init__(self, query, result, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f'Newegg search: {query}')
        self.resize(1050, 560)
        self.setStyleSheet("""
            QDialog { background:#0b1120; color:#f8fafc; }
            QLabel { color:#e2e8f0; }
            QTableWidget { background:#0f172a; alternate-background-color:#111c30;
                color:#f8fafc; gridline-color:#253047; selection-background-color:#1e3a8a;
                border:1px solid #29364d; }
            QHeaderView::section { background:#172338; color:#cbd5e1;
                padding:8px; border:none; font-weight:700; }
            QTableWidget::item { color:#f8fafc; padding:6px; }
            QPushButton { background:#172554; color:#eff6ff; border:1px solid #1d4ed8;
                border-radius:7px; padding:8px 12px; }
            QScrollBar:vertical { background:#0f172a; width:8px; margin:2px; border:none; }
            QScrollBar::handle:vertical { background:#334155; border-radius:4px; min-height:24px; }
            QScrollBar::handle:vertical:hover { background:#475569; }
            QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical { background:transparent; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0px; background:none; border:none; }
            QScrollBar:horizontal { background:#0f172a; height:8px; margin:2px; border:none; }
            QScrollBar::handle:horizontal { background:#334155; border-radius:4px; min-width:24px; }
            QScrollBar::sub-page:horizontal, QScrollBar::add-page:horizontal { background:transparent; }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width:0px; background:none; border:none; }
        """)
        self.products = result["products"]
        layout = QVBoxLayout(self)
        summary = QLabel(
            f"{result['total']} result(s) found · Page {result['page']} / {result['total_pages']}"
        )
        summary.setStyleSheet("color:#94a3b8; padding:4px;")
        layout.addWidget(summary)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["PRODUCT", "PRICE (USD)", "RATING", "REVIEWS"]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 4):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.table.setRowCount(len(self.products))
        for row, product in enumerate(self.products):
            values = [product["name"], product["price_text"] or "—",
                      str(product["rating"]), str(product["reviews"])]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setForeground(QColor("#f8fafc"))
                if col == 0 and product["url"]:
                    item.setToolTip("Double-click to open product on Newegg")
                self.table.setItem(row, col, item)
        self.table.cellDoubleClicked.connect(self.open_product)
        layout.addWidget(self.table)
        note = QLabel("Prices are taken from Newegg's FinalPrice field (UnitCost is used only as a fallback). Stock availability is omitted because the search response does not provide a reliable stock-status field. Double-click a row to open its Newegg page. Search response is saved to newegg_last_response.json for troubleshooting.")
        note.setWordWrap(True)
        note.setStyleSheet("color:#94a3b8; font-size:9pt;")
        layout.addWidget(note)
        buttons = QDialogButtonBox()
        self.btnTrack = buttons.addButton("＋ Track selected product", QDialogButtonBox.AcceptRole)
        self.btnTrack.setEnabled(bool(self.products))
        buttons.addButton(QDialogButtonBox.Close)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if self.products:
            self.table.selectRow(0)

    def selected_product(self):
        row = self.table.currentRow()
        return self.products[row] if 0 <= row < len(self.products) else None

    def open_product(self, row, _column):
        if 0 <= row < len(self.products) and self.products[row]["url"]:
            QDesktopServices.openUrl(QUrl(self.products[row]["url"]))


class PriceMonitor:
    def __init__(self, ui_window):
        self.ui = ui_window
        self.db = PriceDatabase()
        self.newegg = NeweggCatalogClient()
        self._setup_table()
        self._add_controls()
        self._setup_header()
        self._connect_signals()
        self.chart = PriceTrendChart(self.ui)
        trend_layout = self.w("trendLayout")
        placeholder = self.w("chartPlaceholder")
        trend_layout.removeWidget(placeholder)
        placeholder.hide()
        trend_layout.addWidget(self.chart, 1)
        self._history_worker = None
        self._msrp_workers = {}
        self._reclassify_existing_products()
        self.apply_theme(self.settings.value("theme", "Dark"))
        self.table.verticalHeader().setDefaultSectionSize(30 if self.settings.value("compact_rows", False, type=bool) else 42)
        self.refresh_table()
        self.update_metrics()
        self.w("statusbar").showMessage(f"SQLite database: {DB_PATH.name}")

    def w(self, name):
        obj = self.ui.findChild(QObject, name)
        if obj is None:
            raise RuntimeError(f"Widget/layout not found in main_window.ui: {name}")
        return obj

    def _setup_table(self):
        self.table = self.w("tableProducts")
        self.table.setRowCount(0)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(
            ["PRODUCT", "CATEGORY", "PRICE (USD)", "LAUNCH MSRP", "LAST UPDATED"]
        )
        self.table.setColumnWidth(0, 390)
        self.table.setColumnWidth(1, 125)
        self.table.setColumnWidth(2, 120)
        self.table.setColumnWidth(3, 145)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QTableWidget.ScrollPerPixel)
        self.table.verticalScrollBar().setSingleStep(18)
        self.table.horizontalScrollBar().setSingleStep(18)
        self.table.cellDoubleClicked.connect(self.open_tracked_product)

    def _setup_header(self):
        """Thay thế vùng Hardware overview + NEWEGG SOURCE bằng banner HCMUTE."""
        header_layout = self.w("headerLayout")
        page_title = self.ui.findChild(QLabel, "pageTitle")
        page_subtitle = self.ui.findChild(QLabel, "pageSubtitle")
        source_badge = self.ui.findChild(QLabel, "sourceBadge")

        # Ẩn các widget cũ ở header
        for widget in (page_title, page_subtitle, source_badge):
            if widget is not None:
                widget.hide()

        # Xóa layout con titleLayout nếu còn
        title_layout = self.ui.findChild(QVBoxLayout, "titleLayout")
        if title_layout is not None:
            header_layout.removeItem(title_layout)

        # Tạo khung banner HCMUTE
        banner = QWidget(self.ui)
        banner.setObjectName("hcmuteBanner")
        banner_layout = QHBoxLayout(banner)
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.setSpacing(16)

        # Cụm giữa: Logo lớn sát ngay bên cạnh 3 dòng chữ
        center_layout = QHBoxLayout()
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(14)

        self.hcmute_logo_label = QLabel(banner)
        self.hcmute_logo_label.setAlignment(Qt.AlignCenter)
        self.hcmute_logo_label.setContentsMargins(0, 0, 0, 0)
        logo_size = 96
        logo_path = None
        for candidate in ("logo.jpg", "logo.png", "hcmute_logo.jpg", "hcmute_logo.png", "logo_hcmute.jpg", "logo_hcmute.png"):
            p = APP_DIR / candidate
            if p.exists():
                logo_path = p
                break
        if logo_path is not None:
            pix = QPixmap(str(logo_path))
            if not pix.isNull():
                self.hcmute_logo_label.setPixmap(
                    pix.scaled(logo_size, logo_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
                self.hcmute_logo_label.setFixedSize(logo_size, logo_size)
                self.hcmute_logo_label.setStyleSheet("background: transparent; border: none; padding: 0px; margin: 0px;")
        else:
            self.hcmute_logo_label.setText("HCMUTE")
            self.hcmute_logo_label.setFixedSize(logo_size, logo_size)
            self.hcmute_logo_label.setStyleSheet(
                "font-weight: 800; color: #38bdf8; border: 1px dashed #38bdf8; border-radius: 8px;"
            )
        center_layout.addWidget(self.hcmute_logo_label, 0, Qt.AlignVCenter)

        # 3 dòng chữ bên phải logo
        text_layout = QVBoxLayout()
        text_layout.setSpacing(2)
        text_layout.setContentsMargins(0, 0, 0, 0)

        self.lbl_school = QLabel("TRƯỜNG ĐẠI HỌC CÔNG NGHỆ KỸ THUẬT TP.HCM", banner)
        self.lbl_faculty = QLabel("KHOA ĐIỆN - ĐIỆN TỬ", banner)
        self.lbl_subject = QLabel("CƠ SỞ ỨNG DỤNG VÀ IOT", banner)

        for lbl in (self.lbl_school, self.lbl_faculty, self.lbl_subject):
            lbl.setAlignment(Qt.AlignCenter)
            text_layout.addWidget(lbl)

        center_layout.addLayout(text_layout, 0)
        banner_layout.addStretch(1)
        banner_layout.addLayout(center_layout, 0)
        banner_layout.addStretch(1)

        # 2 dòng thông tin sinh viên bên phải
        student_layout = QVBoxLayout()
        student_layout.setSpacing(2)
        student_layout.setContentsMargins(0, 0, 4, 0)

        self.lbl_student_name = QLabel("Võ Đăng Thành", banner)
        self.lbl_student_id = QLabel("24119196", banner)
        for lbl in (self.lbl_student_name, self.lbl_student_id):
            lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            student_layout.addWidget(lbl)

        banner_layout.addLayout(student_layout, 0)
        header_layout.insertWidget(0, banner, 1)
        self._style_header(self.settings.value("theme", "Dark"))

    def _style_header(self, theme):
        if not hasattr(self, "lbl_school"):
            return
        if theme == "Light":
            school_color = "#0f172a"
            faculty_color = "#1d4ed8"
            subject_color = "#334155"
        else:
            school_color = "#f8fafc"
            faculty_color = "#93c5fd"
            subject_color = "#cbd5e1"
        self.lbl_school.setStyleSheet(f"font-size: 16pt; font-weight: 800; color: {school_color};")
        self.lbl_faculty.setStyleSheet(f"font-size: 12pt; font-weight: 700; color: {faculty_color};")
        self.lbl_subject.setStyleSheet(f"font-size: 11pt; font-weight: 600; color: {subject_color};")
        if hasattr(self, "lbl_student_name"):
            self.lbl_student_name.setStyleSheet(f"font-size: 11pt; font-weight: 700; color: {school_color};")
            self.lbl_student_id.setStyleSheet(f"font-size: 11pt; font-weight: 700; color: {subject_color};")

    def _add_controls(self):
        self.btnSettings = self.w("navSettings")
        self.settings = QSettings("PCMonitor", "ComponentPriceTracker")
        self.confirm_delete = self.settings.value("confirm_delete", True, type=bool)
        self.active_nav_name = "navDashboard"
        self.current_category = "All categories"
        self.nav_buttons = {
            "navDashboard": self.w("navDashboard"),
            "navGPU": self.w("navGPU"),
            "navCPU": self.w("navCPU"),
            "navMemory": self.w("navMemory"),
            "navStorage": self.w("navStorage"),
            "navMotherboard": self.w("navMotherboard"),
        }

        # Ẩn dòng footerNote ("Prices shown are sample placeholders...")
        footer_note = self.ui.findChild(QLabel, "footerNote")
        if footer_note is not None:
            content_layout = self.ui.findChild(QVBoxLayout, "contentLayout")
            if content_layout is not None:
                content_layout.removeWidget(footer_note)
            footer_note.hide()

        self._original_styles = {}
        for widget in self.ui.findChildren(QWidget):
            self._original_styles[widget] = widget.styleSheet()
        self._original_styles[self.ui] = self.ui.styleSheet()

        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_product_context_menu)

        watch_layout = self.w("watchLayout")
        btn_add_alert = self.w("btnAddAlert")

        for i in range(watch_layout.count()):
            item = watch_layout.itemAt(i)
            w = item.widget() if item else None
            if isinstance(w, QLabel) and w.objectName() != "watchTitle":
                txt = (w.text() or "").strip().lower()
                if "set a target price" in txt or "get notified" in txt:
                    w.hide()

        self.alert_list = QListWidget()
        self.alert_list.setSelectionMode(QListWidget.SingleSelection)
        self.alert_list.setWordWrap(True)
        self.alert_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.alert_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.alert_list.verticalScrollBar().setSingleStep(18)
        self.alert_list.setSpacing(3)
        self.alert_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.alert_list.itemSelectionChanged.connect(self._on_alert_selection_changed)
        self.alert_list.customContextMenuRequested.connect(self._on_alert_context_menu)
        watch_layout.insertWidget(3, self.alert_list, 2)

        watch_layout.removeWidget(btn_add_alert)
        btn_add_alert.setText("+ Add price watch")
        btn_add_alert.show()
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_add_alert.setStyleSheet(
            "QPushButton { background:#1d4ed8; color:#ffffff; border:1px solid #2563eb; "
            "border-radius:8px; padding:9px 12px; font-weight:700; }"
            "QPushButton:hover { background:#1e40af; }"
        )
        self.btnRemoveAlert = QPushButton("Remove")
        self.btnRemoveAlert.setEnabled(False)
        self.btnRemoveAlert.clicked.connect(self.remove_selected_alert)

        btn_row.addWidget(btn_add_alert, 1)
        btn_row.addWidget(self.btnRemoveAlert)
        watch_layout.addLayout(btn_row)

    def _connect_signals(self):
        self.w("btnSearch").clicked.connect(self.search_newegg)
        self.w("txtSearch").returnPressed.connect(self.search_newegg)
        self.w("btnRefresh").clicked.connect(self.refresh_from_newegg)
        self.btnSettings.clicked.connect(self.show_settings)
        self.w("btnAddAlert").clicked.connect(self.add_price_alert)
        self.table.itemSelectionChanged.connect(self.update_price_trend)
        self.w("navDashboard").clicked.connect(lambda: self.select_category("All categories", "Hardware overview"))
        self.w("navGPU").clicked.connect(lambda: self.select_category("Graphics cards", "Graphics Cards"))
        self.w("navCPU").clicked.connect(lambda: self.select_category("Processors", "Processors"))
        self.w("navMemory").clicked.connect(lambda: self.select_category("Memory", "Memory"))
        self.w("navStorage").clicked.connect(lambda: self.select_category("Storage", "Storage"))
        self.w("navMotherboard").clicked.connect(lambda: self.select_category("Motherboards", "Motherboards"))

    def refresh_table(self):
        keyword = self.w("txtSearch").text().strip()
        category = self.current_category
        rows = self.db.all_products(keyword, category)
        self.table.setRowCount(len(rows))
        for r, product in enumerate(rows):
            msrp_currency = product["msrp_currency"] or "USD"
            msrp_symbol = {"USD": "$", "VND": "₫", "EUR": "€"}.get(msrp_currency, "")
            msrp_display = (f"{msrp_symbol}{product['launch_msrp']:,.2f} {msrp_currency}"
                            if product["launch_msrp"] is not None else "—")
            values = [product["name"], product["category"],
                      f"${product['price']:,.2f}" if product["price"] is not None else "—",
                      msrp_display, format_timestamp_utc7(product["updated_at"])]
            for c, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setForeground(QColor("#0f172a" if self.settings.value("theme", "Dark") == "Light" else "#f8fafc"))
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if c in (2, 3):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 3:
                    item.setToolTip(
                        f"Source: {product['msrp_source_url'] or 'Not provided'}\n"
                        f"Status: {product['msrp_status'] or 'pending'}\n"
                        "For GPU partner cards, this is the reference GPU model MSRP, not necessarily the board-partner card's own launch price."
                    )
                self.table.setItem(r, c, item)
            self.table.item(r, 0).setData(Qt.UserRole, product["product_url"] or "")
            self.table.item(r, 0).setData(Qt.UserRole + 1, product["id"])
        self.update_metrics()
        self.update_alert_summary()
        self.update_price_trend()

    def update_price_trend(self):
        if not hasattr(self, "chart"):
            return
        row = self.table.currentRow()
        dark = self.settings.value("theme", "Dark") != "Light"
        if row < 0:
            self.chart.set_data([], [], "Select a component to view its 4-month price history", dark)
            return
        item = self.table.item(row, 0)
        product_id = item.data(Qt.UserRole + 1) if item else None
        if product_id is None:
            return
        product = self.db.conn.execute("SELECT name, category FROM products WHERE id=?", (product_id,)).fetchone()
        if not product:
            return
        cutoff = (datetime.now(VN_TZ) - timedelta(days=122)).strftime("%Y-%m-%d")
        local_rows = self.db.conn.execute(
            "SELECT checked_at, price FROM price_history WHERE product_id=? AND substr(checked_at,1,10)>=? ORDER BY checked_at",
            (product_id, cutoff)
        ).fetchall()
        local = [(r[0], float(r[1])) for r in local_rows]
        self.chart.set_data([], local, "Loading 4-month price history…", dark)
        if self._history_worker and self._history_worker.isRunning():
            try:
                self._history_worker.finished_data.disconnect()
            except Exception:
                pass
            self._history_worker.wait(100)
        self._history_worker = PricifyHistoryWorker(product["name"], product["category"], self.ui)
        self._history_worker.finished_data.connect(
            lambda external, message, pid=product_id, local_data=local: self._show_price_trend(pid, external, message, local_data)
        )
        self._history_worker.start()

    def _show_price_trend(self, product_id, external, message, local):
        item = self.table.item(self.table.currentRow(), 0) if self.table.currentRow() >= 0 else None
        current_id = item.data(Qt.UserRole + 1) if item else None
        if current_id != product_id:
            return
        dark = self.settings.value("theme", "Dark") != "Light"
        if external and local:
            message += "  |  Orange: this app’s Newegg observations"
        elif local:
            message = "No exact public match · Orange: this app’s Newegg observations"
        self.chart.set_data(external, local, message, dark)

    def _reclassify_existing_products(self):
        rows = self.db.conn.execute(
            "SELECT id, name, category FROM products"
        ).fetchall()
        for row in rows:
            guessed = self._guess_category(row["name"])
            if guessed != "Other" and guessed != row["category"]:
                self.db.conn.execute(
                    "UPDATE products SET category=? WHERE id=?", (guessed, row["id"])
                )
        self.db.conn.commit()

    def select_category(self, category, title):
        nav_by_category = {
            "All categories": "navDashboard",
            "Graphics cards": "navGPU",
            "Processors": "navCPU",
            "Memory": "navMemory",
            "Storage": "navStorage",
            "Motherboards": "navMotherboard",
        }
        self.set_active_navigation(nav_by_category.get(category, "navDashboard"))
        self.current_category = category
        self.w("txtSearch").clear()
        self.w("pageTitle").setText(title)
        self.refresh_table()

    def set_active_navigation(self, active_name):
        self.active_nav_name = active_name
        light = self.settings.value("theme", "Dark") == "Light"
        if light:
            active_style = (
                "background-color:#dbeafe;color:#1d4ed8;"
                "border-left:3px solid #2563eb;border-radius:8px;"
                "text-align:left;padding:12px 14px;font-weight:700;"
            )
        else:
            active_style = (
                "background-color:#172554;color:#93c5fd;"
                "border-left:3px solid #3b82f6;border-radius:8px;"
                "text-align:left;padding:12px 14px;font-weight:700;"
            )
        for name, button in self.nav_buttons.items():
            button.setStyleSheet(active_style if name == active_name else "")

    def show_product_context_menu(self, position):
        item = self.table.itemAt(position)
        if item is None:
            return
        row = item.row()
        self.table.selectRow(row)
        name_item = self.table.item(row, 0)
        product_id = name_item.data(Qt.UserRole + 1) if name_item else None
        if product_id is None:
            return

        menu = QMenu(self.ui)
        menu.setStyleSheet("""
            QMenu {
                background: #111c30; color: #e2e8f0;
                border: 1px solid #334155; border-radius: 10px; padding: 6px;
            }
            QMenu::item {
                padding: 9px 28px 9px 12px; border-radius: 6px; min-width: 180px;
            }
            QMenu::item:selected { background: #1e3a8a; color: #ffffff; }
            QMenu::separator { height: 1px; background: #334155; margin: 5px 8px; }
        """)
        update_action = QAction("↻   Update price only", menu)
        msrp_action = QAction("$   Look up launch MSRP automatically", menu)
        remove_action = QAction("✕   Remove component", menu)
        menu.addAction(update_action)
        menu.addAction(msrp_action)
        menu.addSeparator()
        menu.addAction(remove_action)

        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen == update_action:
            self.update_single_product_price(product_id)
        elif chosen == msrp_action:
            product = self.db.conn.execute(
                "SELECT name, category FROM products WHERE id=?", (product_id,)
            ).fetchone()
            if product:
                self.lookup_launch_msrp(product_id, product["name"], product["category"])
        elif chosen == remove_action:
            self.delete_selected_product()

    def update_single_product_price(self, product_id):
        product = self.db.conn.execute(
            "SELECT * FROM products WHERE id=?", (product_id,)
        ).fetchone()
        if product is None:
            return
        if not product["item_number"]:
            QMessageBox.information(
                self.ui, "Cannot update price",
                "Component này chưa có Newegg Item Number nên không thể cập nhật giá riêng."
            )
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            found = self.newegg.get_product(product["name"], product["item_number"])
            if not found:
                raise RuntimeError("Không tìm thấy sản phẩm trên Newegg.")
            if found["price"] is None:
                raise RuntimeError("Newegg không trả về giá hợp lệ.")

            self.db.update_product(product_id, found["price"], found["availability"])
            alerts = self.db.conn.execute(
                "SELECT id, target_price FROM price_alerts "
                "WHERE product_id=? AND enabled=1", (product_id,)
            ).fetchall()
            reached = []
            for alert in alerts:
                if found["price"] <= alert["target_price"]:
                    self.db.conn.execute(
                        "UPDATE price_alerts SET enabled=0 WHERE id=?", (alert["id"],)
                    )
                    reached.append(alert["target_price"])
            self.db.conn.commit()

        except requests.RequestException as exc:
            QMessageBox.warning(
                self.ui, "Newegg connection error",
                f"Không kết nối được Newegg.\n\n{exc}"
            )
            return
        except Exception as exc:
            QMessageBox.warning(self.ui, "Price update failed", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()

        self.refresh_table()
        self.w("statusbar").showMessage(
            f"Updated price: {product['name']} · ${found['price']:,.2f}", 7000
        )
        if reached:
            targets = ", ".join(f"${value:,.2f}" for value in reached)
            QMessageBox.information(
                self.ui, "Price target reached",
                f"{product['name']} is now ${found['price']:,.2f}. "
                f"Target reached: {targets}"
            )

    def delete_selected_product(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self.ui, "Remove product", "Select a tracked product first.")
            return
        item = self.table.item(row, 0)
        product_id = item.data(Qt.UserRole + 1) if item else None
        product_name = item.text() if item else "this product"
        if product_id is None:
            return
        if self.confirm_delete:
            answer = QMessageBox.question(
                self.ui, "Remove from watchlist",
                f"Remove {product_name} and its price history from this watchlist?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if answer != QMessageBox.Yes:
                return
        try:
            self.db.delete_product(product_id)
        except sqlite3.Error as exc:
            QMessageBox.warning(
                self.ui, "Remove product failed",
                f"Could not remove {product_name}. The database was not changed.\n\n{exc}"
            )
            return
        self.refresh_table()
        self.w("statusbar").showMessage(f"Removed: {product_name}", 5000)

    def add_price_alert(self):
        products = self.db.all_products()
        if not products:
            QMessageBox.information(self.ui, "Price watch", "Track a product before creating a price alert.")
            return
        dialog = QDialog(self.ui)
        dialog.setWindowTitle("Add price alert")
        dialog.setMinimumWidth(390)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        product_combo = QComboBox()
        for product in products:
            price = f" · ${product['price']:,.2f}" if product['price'] is not None else " · no price yet"
            product_combo.addItem(product['name'] + price, product['id'])
        target = QDoubleSpinBox()
        target.setRange(0.01, 10000000)
        target.setDecimals(2)
        target.setPrefix("$ ")
        selected_product = products[0]
        if selected_product["price"] is not None:
            target.setValue(max(0.01, round(selected_product["price"] * 0.90, 2)))
        else:
            target.setValue(100.00)
        form.addRow("Product", product_combo)
        form.addRow("Alert when price is at or below", target)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.db.add_alert(product_combo.currentData(), target.value())
            self.update_alert_summary()
            self.w("statusbar").showMessage("Price alert saved", 5000)

    def _on_alert_selection_changed(self):
        item = self.alert_list.currentItem()
        payload = item.data(Qt.UserRole) if item else None
        self.btnRemoveAlert.setEnabled(isinstance(payload, dict))

    def _on_alert_context_menu(self, pos):
        item = self.alert_list.itemAt(pos)
        if not item:
            return
        payload = item.data(Qt.UserRole)
        if not isinstance(payload, dict):
            return
        self.alert_list.setCurrentItem(item)

        menu = QMenu(self.ui)
        act_remove_alert = QAction("Remove alert", menu)
        act_remove_product = QAction("Remove component from watchlist", menu)
        menu.addAction(act_remove_alert)
        menu.addAction(act_remove_product)

        chosen = menu.exec(self.alert_list.viewport().mapToGlobal(pos))
        if chosen == act_remove_alert:
            self.remove_selected_alert()
        elif chosen == act_remove_product:
            product_id = int(payload["product_id"])
            product = self.db.conn.execute(
                "SELECT name FROM products WHERE id=?", (product_id,)
            ).fetchone()
            name = product["name"] if product else item.text()
            if self.confirm_delete:
                ans = QMessageBox.question(
                    self.ui, "Remove from watchlist",
                    f"Remove {name} and its price history from this watchlist?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No
                )
                if ans != QMessageBox.Yes:
                    return
            try:
                self.db.delete_product(product_id)
            except sqlite3.Error as exc:
                QMessageBox.warning(self.ui, "Remove product failed", str(exc))
                return
            self.refresh_table()
            self.w("statusbar").showMessage(f"Removed: {name}", 5000)

    def remove_selected_alert(self):
        item = self.alert_list.currentItem()
        if not item:
            return
        payload = item.data(Qt.UserRole)
        if not isinstance(payload, dict):
            return
        alert_id = int(payload["alert_id"])
        if self.confirm_delete:
            ans = QMessageBox.question(
                self.ui, "Remove price alert",
                f"Remove this alert?\n\n{item.text()}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No
            )
            if ans != QMessageBox.Yes:
                return
        self.db.delete_alert(alert_id)
        self.update_alert_summary()
        self.w("statusbar").showMessage("Removed price alert", 5000)

    def update_alert_summary(self):
        alerts = self.db.all_alerts()
        self.alert_list.clear()
        self.btnRemoveAlert.setEnabled(False)
        if not alerts:
            empty = QListWidgetItem("Select a component or click + Add price watch")
            empty.setFlags(Qt.NoItemFlags)
            empty.setTextAlignment(Qt.AlignCenter)
            self.alert_list.addItem(empty)
            return

        for alert in alerts:
            current = f"${alert['price']:,.2f}" if alert['price'] is not None else "N/A"
            target = f"${alert['target_price']:,.2f}"
            state = ""
            if alert['price'] is not None and alert['price'] <= alert['target_price']:
                state = " · TARGET REACHED"
            elif not alert["enabled"]:
                state = " · TRIGGERED"
            item = QListWidgetItem(f"{alert['name']}\nNow {current}  ·  Target {target}{state}")
            item.setData(
                Qt.UserRole,
                {"alert_id": int(alert["id"]), "product_id": int(alert["product_id"])},
            )
            self.alert_list.addItem(item)

    def show_settings(self):
        dialog = QDialog(self.ui)
        dialog.setWindowTitle("Settings")
        dialog.setMinimumWidth(380)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        theme = QComboBox()
        theme.addItems(["Dark", "Light"])
        theme.setCurrentText(self.settings.value("theme", "Dark"))
        confirm = QCheckBox("Ask before removing a tracked product")
        confirm.setChecked(self.confirm_delete)
        compact = QCheckBox("Use compact table rows")
        compact.setChecked(self.settings.value("compact_rows", False, type=bool))
        api_key = QLineEdit(self.settings.value("brave_api_key", ""))
        api_key.setEchoMode(QLineEdit.Password)
        api_key.setPlaceholderText("Paste Brave Search API key")
        form.addRow("Appearance", theme)
        form.addRow("Brave API key (optional)", api_key)
        layout.addLayout(form)
        layout.addWidget(confirm)
        layout.addWidget(compact)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.confirm_delete = confirm.isChecked()
            self.settings.setValue("confirm_delete", self.confirm_delete)
            self.settings.setValue("compact_rows", compact.isChecked())
            self.settings.setValue("theme", theme.currentText())
            self.settings.setValue("brave_api_key", api_key.text().strip())
            self.apply_theme(theme.currentText())
            self.table.verticalHeader().setDefaultSectionSize(30 if compact.isChecked() else 42)
            self.w("statusbar").showMessage("Settings saved", 4000)

    def apply_theme(self, theme):
        light = {
            "#0b1120": "#f8fafc", "#0f172a": "#ffffff", "#111c30": "#f1f5f9",
            "#172338": "#e2e8f0", "#253047": "#cbd5e1", "#29364d": "#cbd5e1",
            "#334155": "#cbd5e1", "#f8fafc": "#0f172a", "#f1f5f9": "#0f172a",
            "#e2e8f0": "#1e293b", "#dbeafe": "#1e293b", "#94a3b8": "#475569",
            "#64748b": "#64748b", "#0b1425": "#f1f5f9", "#052e24": "#dcfce7",
            "#86efac": "#166534", "#14532d": "#86efac", "#172554": "#dbeafe",
            "#93c5fd": "#1d4ed8", "#1e3a8a": "#bfdbfe"
        }
        for widget, original in self._original_styles.items():
            if theme == "Light":
                pattern = "|".join(re.escape(key) for key in sorted(light, key=len, reverse=True))
                styled = re.sub(pattern, lambda match: light[match.group(0)], original)
                widget.setStyleSheet(styled)
            else:
                widget.setStyleSheet(original)

        # Ghi đè scrollbar phẳng (xóa hiệu ứng caro/rỗ ở sub-page và add-page)
        if theme == "Light":
            flat_scrollbar = """
                QScrollBar:vertical {
                    background: #f1f5f9; width: 8px; margin: 2px; border: none;
                }
                QScrollBar::handle:vertical {
                    background: #94a3b8; border-radius: 4px; min-height: 24px;
                }
                QScrollBar::handle:vertical:hover { background: #64748b; }
                QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical {
                    background: transparent;
                }
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                    height: 0px; background: none; border: none;
                }
                QScrollBar:horizontal {
                    background: #f1f5f9; height: 8px; margin: 2px; border: none;
                }
                QScrollBar::handle:horizontal {
                    background: #94a3b8; border-radius: 4px; min-width: 24px;
                }
                QScrollBar::sub-page:horizontal, QScrollBar::add-page:horizontal {
                    background: transparent;
                }
                QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
                    width: 0px; background: none; border: none;
                }
            """
        else:
            flat_scrollbar = """
                QScrollBar:vertical {
                    background: #0f172a; width: 8px; margin: 2px; border: none;
                }
                QScrollBar::handle:vertical {
                    background: #334155; border-radius: 4px; min-height: 24px;
                }
                QScrollBar::handle:vertical:hover { background: #475569; }
                QScrollBar::sub-page:vertical, QScrollBar::add-page:vertical {
                    background: transparent;
                }
                QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                    height: 0px; background: none; border: none;
                }
                QScrollBar:horizontal {
                    background: #0f172a; height: 8px; margin: 2px; border: none;
                }
                QScrollBar::handle:horizontal {
                    background: #334155; border-radius: 4px; min-width: 24px;
                }
                QScrollBar::sub-page:horizontal, QScrollBar::add-page:horizontal {
                    background: transparent;
                }
                QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
                    width: 0px; background: none; border: none;
                }
            """
        self.ui.setStyleSheet(self.ui.styleSheet() + "\n" + flat_scrollbar)
        self.table.setStyleSheet(self.table.styleSheet() + "\n" + flat_scrollbar)

        self._style_header(theme)
        self.set_active_navigation(self.active_nav_name)
        if hasattr(self, "alert_list"):
            if theme == "Light":
                self.alert_list.setStyleSheet("""
                    QListWidget {
                        background:#ffffff; color:#0f172a;
                        border:1px solid #cbd5e1; border-radius:8px; padding:8px;
                    }
                    QListWidget::item { padding:6px 8px; border-radius:6px; }
                    QListWidget::item:selected {
                        background:#dbeafe; color:#1d4ed8;
                        border-left:3px solid #2563eb;
                    }
                """ + flat_scrollbar)
                if hasattr(self, "btnRemoveAlert"):
                    self.btnRemoveAlert.setStyleSheet(
                        "QPushButton { background:#fee2e2; color:#991b1b; border:1px solid #fca5a5; "
                        "border-radius:8px; padding:9px 12px; font-weight:700; }"
                        "QPushButton:hover { background:#fecaca; }"
                        "QPushButton:disabled { background:#f1f5f9; color:#94a3b8; border-color:#cbd5e1; }"
                    )
            else:
                self.alert_list.setStyleSheet("""
                    QListWidget {
                        background:#0b1425; color:#e2e8f0;
                        border:1px solid #253047; border-radius:8px; padding:8px;
                    }
                    QListWidget::item { padding:6px 8px; border-radius:6px; }
                    QListWidget::item:selected {
                        background:#172554; color:#93c5fd;
                        border-left:3px solid #3b82f6;
                    }
                """ + flat_scrollbar)
                if hasattr(self, "btnRemoveAlert"):
                    self.btnRemoveAlert.setStyleSheet(
                        "QPushButton { background:#450a0a; color:#fca5a5; border:1px solid #991b1b; "
                        "border-radius:8px; padding:9px 12px; font-weight:700; }"
                        "QPushButton:hover { background:#7f1d1d; }"
                        "QPushButton:disabled { background:#0f172a; color:#475569; border-color:#1e293b; }"
                    )
        if hasattr(self, "btnAddAlert") or self.ui.findChild(QPushButton, "btnAddAlert"):
            btn_add = self.w("btnAddAlert")
            btn_add.setText("+ Add price watch")
            btn_add.show()

    def update_metrics(self):
        total = self.db.conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        self.w("metricValue1").setText(f"{total:02d}")
        mapped_cat = CATEGORY_MAP.get(self.current_category, "Other")
        if mapped_cat != "Other" and self.current_category != "All categories":
            cheapest = self.db.conn.execute(
                "SELECT MIN(launch_msrp) FROM products WHERE category=? AND launch_msrp IS NOT NULL AND COALESCE(msrp_currency, 'USD')='USD'",
                (mapped_cat,)
            ).fetchone()[0]
        else:
            cheapest = self.db.conn.execute(
                "SELECT MIN(launch_msrp) FROM products WHERE launch_msrp IS NOT NULL AND COALESCE(msrp_currency, 'USD')='USD'"
            ).fetchone()[0]
        self.w("metricValue2").setText(f"${cheapest:,.2f}" if cheapest is not None else "—")
        label_obj = self.ui.findChild(QLabel, "metricLabel2")
        if label_obj is not None:
            label_obj.setText("LAUNCH MSRP")
        self.w("metricHint2").hide()
        latest = self.db.conn.execute("SELECT MAX(updated_at) FROM products").fetchone()[0]
        if latest:
            try:
                dt = datetime.fromisoformat(latest)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=VN_TZ)
                else:
                    dt = dt.astimezone(VN_TZ)
                self.w("metricValue3").setText(dt.strftime("%H:%M"))
                self.w("metricHint3").setText(dt.strftime("%d/%m/%Y · UTC+7"))
            except ValueError:
                self.w("metricValue3").setText("--:--")
        else:
            self.w("metricValue3").setText("--:--")
            self.w("metricHint3").setText("Waiting for first price check")

    def _guess_category(self, title):
        text = title.lower()
        if any(x in text for x in ("intel core", "core ultra", "ryzen", "threadripper", "desktop processor", "processor", "lga 1700", "lga 1851", "socket am4", "socket am5")):
            if "motherboard" not in text and "mainboard" not in text:
                return "CPU"
        if "motherboard" in text or "mainboard" in text:
            return "Motherboard"
        if any(x in text for x in ("geforce", "rtx ", "gtx ", "radeon rx", "rx ", "graphics card", "video card")):
            return "GPU"
        if any(x in text for x in ("ddr4", "ddr5", "udimm", "so-dimm", "sodimm", "memory kit")):
            return "Memory"
        if any(x in text for x in ("ssd", "nvme", "m.2", "solid state", "hard drive", "hdd")):
            return "SSD"
        return "Other"

    def search_newegg(self):
        query = self.w("txtSearch").text().strip()
        if not query:
            QMessageBox.information(self.ui, "Search Newegg", "Nhập tên hoặc model linh kiện, ví dụ RTX 4060.")
            self.w("txtSearch").setFocus()
            return
        self.w("btnSearch").setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = self.newegg.search(query)
        except requests.RequestException as exc:
            QMessageBox.warning(self.ui, "Newegg connection error", f"Không kết nối được Newegg.\n\n{exc}")
            return
        except Exception as exc:
            QMessageBox.warning(self.ui, "Newegg search error", str(exc))
            return
        finally:
            QApplication.restoreOverrideCursor()
            self.w("btnSearch").setEnabled(True)
        if not result["products"]:
            QMessageBox.information(self.ui, "No results", "Không tìm thấy sản phẩm. Thử từ khóa khác nhé.")
            return
        dialog = SearchResultsDialog(query, result, self.ui)
        if dialog.exec() == QDialog.Accepted:
            product = dialog.selected_product()
            if not product:
                return
            guessed = self._guess_category(product["name"])
            category = guessed if guessed != "Other" else CATEGORY_MAP.get(self.current_category, "Other")
            try:
                product_id, created = self.db.add_product(
                    product["name"], category, product["item_number"],
                    product["price"], product["availability"], product["url"]
                )
                self.lookup_launch_msrp(product_id, product["name"], category)
                self.refresh_table()
                status = "Added to watchlist" if created else "Product already tracked; details updated"
                status += " · Đang tự tìm Launch MSRP"
                self.w("statusbar").showMessage(f"{status}: {product['name']}", 9000)
            except sqlite3.Error as exc:
                QMessageBox.critical(self.ui, "SQLite error", str(exc))

    def lookup_launch_msrp(self, product_id, product_name, category):
        if product_id in self._msrp_workers and self._msrp_workers[product_id].isRunning():
            return
        api_key = self.settings.value("brave_api_key", "").strip()
        provider = "Brave" if api_key else "DuckDuckGo (miễn phí)"
        worker = MSRPAutofillWorker(product_id, product_name, category, api_key, self.ui)
        worker.finished_data.connect(self.on_msrp_lookup_finished)
        worker.finished.connect(lambda pid=product_id: self._msrp_workers.pop(pid, None))
        self._msrp_workers[product_id] = worker
        self.w("statusbar").showMessage(f"Đang tự tìm Launch MSRP cho {product_name} bằng {provider}…", 0)
        worker.start()

    def on_msrp_lookup_finished(self, product_id, result):
        self.db.update_launch_msrp(product_id, result)
        self.refresh_table()
        if result.get("launch_msrp") is not None:
            self.w("statusbar").showMessage(
                f"Tìm thấy MSRP ứng viên: {result['launch_msrp']:,.2f} {result.get('currency', 'USD')} · hãy kiểm tra nguồn.", 9000
            )
        else:
            detail = result.get("source_title") or "Không tìm thấy MSRP đáng tin cậy."
            self.w("statusbar").showMessage(f"Tự tìm MSRP: {detail}", 10000)
            product = self.db.conn.execute(
                "SELECT name FROM products WHERE id=?", (product_id,)
            ).fetchone()
            name = product["name"] if product else "linh kiện này"
            QMessageBox.information(
                self.ui,
                "Không tìm thấy Launch MSRP",
                f"Không tìm thấy Launch MSRP tự động cho:\n{name}"
            )

    def refresh_from_newegg(self):
        products = self.db.conn.execute(
            "SELECT * FROM products WHERE item_number IS NOT NULL AND item_number <> ''"
        ).fetchall()
        if not products:
            QMessageBox.information(
                self.ui, "Nothing to refresh",
                "Watchlist chưa có sản phẩm. Nhập tên linh kiện vào Search, tìm trên Newegg rồi chọn Track selected product."
            )
            return
        self.w("btnRefresh").setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        updated, errors = 0, []
        try:
            for product in products:
                try:
                    found = self.newegg.get_product(product["name"], product["item_number"])
                    if not found:
                        errors.append(f"{product['name']}: không tìm thấy trên Newegg")
                        continue
                    if found["price"] is None:
                        errors.append(f"{product['name']}: Newegg không trả về giá")
                        continue
                    self.db.update_product(product["id"], found["price"], found["availability"])
                    reached = self.db.conn.execute(
                        "SELECT target_price FROM price_alerts WHERE product_id=? AND enabled=1",
                        (product["id"],)
                    ).fetchall()
                    for alert in reached:
                        if found["price"] <= alert["target_price"]:
                            self.db.conn.execute(
                                "UPDATE price_alerts SET enabled=0 WHERE product_id=? AND target_price=?",
                                (product["id"], alert["target_price"])
                            )
                            QMessageBox.information(
                                self.ui, "Price target reached",
                                f"{product['name']} is now ${found['price']:,.2f}, "
                                f"at or below your ${alert['target_price']:,.2f} target."
                            )
                    self.db.conn.commit()
                    updated += 1
                except Exception as exc:
                    errors.append(f"{product['name']}: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self.w("btnRefresh").setEnabled(True)
        self.refresh_table()
        self.update_alert_summary()
        summary = f"Đã cập nhật {updated}/{len(products)} sản phẩm."
        if errors:
            summary += "\n\n" + "\n".join(errors[:8])
        QMessageBox.information(self.ui, "Refresh complete", summary)
        self.w("statusbar").showMessage(summary.splitlines()[0], 8000)

    def stop_workers(self):
        worker = getattr(self, "_history_worker", None)
        if worker and worker.isRunning():
            worker.wait(2500)
        for msrp_worker in list(getattr(self, "_msrp_workers", {}).values()):
            if msrp_worker.isRunning():
                msrp_worker.wait(2500)

    def open_tracked_product(self, row, _column):
        item = self.table.item(row, 0)
        if item:
            url = item.data(Qt.UserRole)
            if url:
                QDesktopServices.openUrl(QUrl(url))


def main():
    app = QApplication(sys.argv)
    ui_file = QFile(str(APP_DIR / "main_window.ui"))
    if not ui_file.open(QFile.ReadOnly):
        raise RuntimeError(f"Cannot open UI file: {APP_DIR / 'main_window.ui'}")
    loader = QUiLoader()
    ui = loader.load(ui_file)
    ui_file.close()
    if ui is None:
        raise RuntimeError("Could not load main_window.ui")
    for lbl in ui.findChildren(QLabel):
        if lbl.text().strip().lower() == "popular components":
            lbl.setText("Selected components")
    controller = PriceMonitor(ui)
    app.aboutToQuit.connect(controller.stop_workers)
    app.aboutToQuit.connect(controller.db.close)
    ui.resize(1440, 900)
    ui.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
P2P-наблюдатель: следит за спредом USDT/RUB на Binance P2P
и присылает уведомление в Телеграм. Сам ничего не покупает и не продаёт.

Настройки можно менять переменными окружения (см. блок SETTINGS).
Обязательные: BOT_TOKEN и CHAT_ID.
"""
import csv
import os
import time
from datetime import datetime

import requests


def env(name, default, cast=str):
    value = os.getenv(name)
    return cast(value) if value not in (None, "") else default


# ----------------------------- SETTINGS -----------------------------
BOT_TOKEN = env("BOT_TOKEN", "")
CHAT_ID = env("CHAT_ID", "")

ASSET = "USDT"
FIAT = "RUB"
AMOUNT_RUB = env("AMOUNT_RUB", 6000, float)      # на какую сумму вы планируете сделку
PAY_TYPES = [p for p in env("PAY_TYPES", "TinkoffNew").split(",") if p]  # один и тот же банк с обеих сторон
FEE_PERCENT = env("FEE_PERCENT", 0.3, float)     # ваша оценка всех комиссий за круг, в %
MIN_SPREAD = env("MIN_SPREAD", 1.0, float)       # присылать, если чистый спред >= этого значения, в %
MIN_ORDERS = env("MIN_ORDERS", 100, int)         # минимум сделок у продавца за месяц
MIN_FINISH_RATE = env("MIN_FINISH_RATE", 0.95, float)  # минимум доли завершённых сделок (0.95 = 95%)
CHECK_EVERY = env("CHECK_EVERY", 20, int)        # как часто проверять, секунды
COOLDOWN = env("COOLDOWN", 600, int)             # не слать уведомления чаще, чем раз в N секунд
RUN_ONCE = env("RUN_ONCE", "0") == "1"           # 1 = одна проверка и выход (для GitHub Actions)
LOG_FILE = env("LOG_FILE", "spread_log.csv")
# --------------------------------------------------------------------

URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"
HEADERS = {
    "Content-Type": "application/json",
    "Origin": "https://p2p.binance.com",
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
}


def fetch_ads(trade_type, pay_types=None, fiat=None, amount=None, quiet=False):
    payload = {
        "asset": ASSET,
        "fiat": fiat or FIAT,
        "tradeType": trade_type,
        "page": 1,
        "rows": 20,
        "payTypes": PAY_TYPES if pay_types is None else pay_types,
        "countries": [],
        "publisherType": None,
        "proMerchantAds": False,
        "shieldMerchantAds": False,
    }
    amt = AMOUNT_RUB if amount is None else amount
    if amt:
        payload["transAmount"] = str(amt)
    r = requests.post(URL, json=payload, headers=HEADERS, timeout=15)
    r.raise_for_status()
    body = r.json()
    ads = body.get("data") or []
    if not ads and not quiet:
        print(f"[{trade_type}] Binance вернул пустой список: {str(body)[:300]}")
    return ads


def check_offer(item):
    """Возвращает (объявление, None) если подходит, иначе (None, причина отказа)."""
    adv = item.get("adv") or {}
    user = item.get("advertiser") or {}
    try:
        offer = {
            "price": float(adv["price"]),
            "min": float(adv.get("minSingleTransAmount") or 0),
            "max": float(adv.get("maxSingleTransAmount") or 0),
            "orders": int(user.get("monthOrderCount") or 0),
            "rate": float(user.get("monthFinishRate") or 0),
            "nick": user.get("nickName") or "?",
        }
    except (KeyError, ValueError, TypeError):
        return None, "непонятный формат"
    if offer["orders"] < MIN_ORDERS:
        return None, "мало сделок"
    if offer["rate"] < MIN_FINISH_RATE:
        return None, "низкий % завершённых"
    if not (offer["min"] <= AMOUNT_RUB <= offer["max"]):
        return None, "не подходит сумма"
    return offer, None


def good_offers(ads):
    """Оставляет только объявления, которые подходят по сумме и по надёжности продавца."""
    return [o for o, _ in (check_offer(i) for i in ads) if o]


def diagnose():
    print("--- Диагностика ---")
    print(f"Настройки: банк={PAY_TYPES}, сумма={AMOUNT_RUB:.0f}, "
          f"мин. сделок={MIN_ORDERS}, мин. % завершённых={MIN_FINISH_RATE}")
    for tt in ("BUY", "SELL"):
        try:
            ads = fetch_ads(tt)
        except Exception as e:
            print(tt, "ошибка:", e)
            continue
        reasons = {}
        for item in ads:
            _, why = check_offer(item)
            reasons[why or "подходит"] = reasons.get(why or "подходит", 0) + 1
        print(f"{tt}: всего объявлений {len(ads)}; разбор: {reasons}")
        if ads:
            u = ads[0].get("advertiser") or {}
            a = ads[0].get("adv") or {}
            print(f"  пример: цена {a.get('price')}, лимиты {a.get('minSingleTransAmount')}-"
                  f"{a.get('maxSingleTransAmount')}, сделок {u.get('monthOrderCount')}, "
                  f"завершено {u.get('monthFinishRate')}")
    print("Проверка с другими параметрами (BUY, 1 страница):")
    probes = [
        ("RUB без банка и без суммы", dict(pay_types=[], amount=0)),
        ("USD без банка и без суммы", dict(pay_types=[], amount=0, fiat="USD")),
        ("EUR без банка и без суммы", dict(pay_types=[], amount=0, fiat="EUR")),
    ]
    for label, kw in probes:
        try:
            ads = fetch_ads("BUY", quiet=True, **kw)
            names = sorted({m.get("identifier") for it in ads
                            for m in ((it.get("adv") or {}).get("tradeMethods") or [])
                            if m.get("identifier")})
            print(f"  {label}: объявлений {len(ads)}" + (f"; оплата: {', '.join(names)}" if names else ""))
        except Exception as e:
            print(f"  {label}: ошибка {e}")


def get_spread():
    # tradeType BUY  = объявления, у которых вы ПОКУПАЕТЕ USDT -> берём самую низкую цену
    # tradeType SELL = объявления, которым вы ПРОДАЁТЕ USDT   -> берём самую высокую цену
    buys = good_offers(fetch_ads("BUY"))
    sells = good_offers(fetch_ads("SELL"))
    if not buys or not sells:
        return None
    buy = min(buys, key=lambda o: o["price"])
    sell = max(sells, key=lambda o: o["price"])
    gross = (sell["price"] / buy["price"] - 1) * 100
    return {"buy": buy, "sell": sell, "gross": gross, "net": gross - FEE_PERCENT}


def send(text):
    if not BOT_TOKEN or not CHAT_ID:
        print("[нет BOT_TOKEN/CHAT_ID, печатаю в консоль]", text)
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text},
            timeout=15,
        )
        if not r.ok:
            print("Ошибка Телеграма:", r.status_code, r.text)
    except requests.RequestException as e:
        print("Не удалось отправить в Телеграм:", e)


def log_row(s):
    if RUN_ONCE:
        return
    try:
        new = not os.path.exists(LOG_FILE)
        with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "buy", "sell", "gross_%", "net_%"])
            w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        s["buy"]["price"], s["sell"]["price"],
                        round(s["gross"], 3), round(s["net"], 3)])
    except OSError:
        pass


def format_alert(s):
    b, c = s["buy"], s["sell"]
    return (
        f"💰 Спред {s['net']:.2f}% (после комиссий), до комиссий {s['gross']:.2f}%\n\n"
        f"Купить USDT: {b['price']:.2f} ₽ ({b['nick']}, {b['orders']} сделок, {b['rate']*100:.0f}%)\n"
        f"Лимит: {b['min']:.0f}–{b['max']:.0f} ₽\n\n"
        f"Продать USDT: {c['price']:.2f} ₽ ({c['nick']}, {c['orders']} сделок, {c['rate']*100:.0f}%)\n"
        f"Лимит: {c['min']:.0f}–{c['max']:.0f} ₽\n\n"
        f"Проверьте объявления в приложении перед сделкой: цены меняются за секунды."
    )


def check_once(last_alert):
    try:
        s = get_spread()
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        print(f"Ошибка Binance {code}.", end=" ")
        if code in (403, 451):
            print("Похоже, Binance не отвечает с этого IP/сервера (блокировка региона).")
        else:
            print("Попробую позже.")
        return last_alert
    except (requests.RequestException, ValueError) as e:
        print("Ошибка сети:", e)
        return last_alert

    if s is None:
        print("Нет подходящих объявлений. Проверьте PAY_TYPES, сумму и фильтры надёжности.")
        diagnose()
        return last_alert

    print(f"{datetime.now():%H:%M:%S} купить {s['buy']['price']:.2f} / продать {s['sell']['price']:.2f} "
          f"/ спред {s['gross']:.2f}% (чистый {s['net']:.2f}%)")
    log_row(s)

    if s["net"] >= MIN_SPREAD and time.time() - last_alert >= COOLDOWN:
        send(format_alert(s))
        return time.time()
    return last_alert


def main():
    if not RUN_ONCE:
        send(f"✅ Наблюдатель запущен. Слежу за {ASSET}/{FIAT}, порог {MIN_SPREAD}% чистого спреда, "
             f"сумма {AMOUNT_RUB:.0f} ₽.")
    last_alert = 0.0
    while True:
        last_alert = check_once(last_alert)
        if RUN_ONCE:
            break
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()

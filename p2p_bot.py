#!/usr/bin/env python3
"""
P2P-наблюдатель для Bybit: следит за спредом USDT/RUB и присылает уведомление в Телеграм.
Сам ничего не покупает и не продаёт.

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
FIAT = env("FIAT", "USD")                        # "USD" доллары, "RUB" рубли, "EUR" евро
# Берутся только объявления, лимиты которых целиком лежат в этом диапазоне (в валюте FIAT):
# минимум объявления не ниже AMOUNT_MIN и максимум не выше AMOUNT_MAX (по умолчанию 10–1000 USD).
AMOUNT_MIN = env("AMOUNT_MIN", 100 if FIAT == "RUB" else 2, float)
AMOUNT_MAX = env("AMOUNT_MAX", 1000000 if FIAT == "RUB" else 8130
                 , float)
# Способы оплаты Bybit задаются числовыми ID через запятую, например "14,185".
# Пусто = любые. Список ID, которые встречаются в объявлениях, печатается в диагностике.
PAY_TYPES = [p.strip() for p in env("PAY_TYPES", "").split(",") if p.strip()]
FEE_PERCENT = env("FEE_PERCENT", 0.3, float)     # ваша оценка всех комиссий за круг, в %
MIN_SPREAD = env("MIN_SPREAD", 0.5, float)       # присылать, если чистый спред >= этого значения, в %
MIN_ORDERS = env("MIN_ORDERS", 100, int)         # минимум сделок у продавца за 30 дней
MIN_FINISH_RATE = env("MIN_FINISH_RATE", 95.0, float)  # минимум доли завершённых сделок, в %
CHECK_EVERY = env("CHECK_EVERY", 20, int)        # как часто проверять, секунды
COOLDOWN = env("COOLDOWN", 600, int)             # не слать уведомления чаще, чем раз в N секунд
RUN_ONCE = env("RUN_ONCE", "0") == "1"           # 1 = одна проверка и выход (для GitHub Actions)
# Запуск кнопкой Run workflow на GitHub = «покажи сейчас»: бот пришлёт текущее состояние в любом случае.
MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
LOG_FILE = env("LOG_FILE", "spread_log.csv")
PAGES = env("PAGES", 3, int)                     # сколько страниц объявлений (по 20 штук) просматривать
# Какая сторона Bybit даёт объявления, у которых вы ПОКУПАЕТЕ USDT ("1" или "0").
# Если в логе «купить» оказывается выше «продать» как раз наоборот от приложения, поменяйте на 0.
BUY_SIDE = env("BUY_SIDE", "1")
# --------------------------------------------------------------------

SELL_SIDE = "0" if BUY_SIDE == "1" else "1"
URL = "https://api2.bybit.com/fiat/otc/item/online"
HEADERS = {
    "Content-Type": "application/json",
    "Origin": "https://www.bybit.com",
    "Referer": "https://www.bybit.com/",
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36",
}


def fetch_ads(side, pay=None, fiat=None, amount=0, quiet=False):
    """Скачивает до PAGES страниц объявлений. Фильтр суммы на стороне Bybit по умолчанию выключен,
    диапазон лимитов проверяем сами в check_offer."""
    ads = []
    body = {}
    for page in range(1, PAGES + 1):
        payload = {
            "userId": "",
            "tokenId": ASSET,
            "currencyId": fiat or FIAT,
            "payment": PAY_TYPES if pay is None else pay,
            "side": side,
            "size": "20",
            "page": str(page),
            "amount": str(int(amount)) if amount else "",
            "authMaker": False,
            "canTrade": False,
        }
        r = requests.post(URL, json=payload, headers=HEADERS, timeout=15)
        r.raise_for_status()
        body = r.json()
        items = (body.get("result") or {}).get("items") or []
        ads.extend(items)
        if len(items) < 20:
            break
    if not ads and not quiet:
        print(f"[side {side}] Bybit вернул пустой список: {str(body)[:300]}")
    return ads


def check_offer(item):
    """Возвращает (объявление, None) если подходит, иначе (None, причина отказа)."""
    try:
        offer = {
            "price": float(item["price"]),
            "min": float(item.get("minAmount") or 0),
            "max": float(item.get("maxAmount") or 0),
            "orders": int(float(item.get("recentOrderNum") or 0)),
            "rate": float(item.get("recentExecuteRate") or 0),
            "nick": item.get("nickName") or "?",
        }
    except (KeyError, ValueError, TypeError):
        return None, "непонятный формат"
    if 0 < offer["rate"] <= 1:      # на случай, если доля пришла как 0.98, а не 98
        offer["rate"] *= 100
    if offer["orders"] < MIN_ORDERS:
        return None, "мало сделок"
    if offer["rate"] < MIN_FINISH_RATE:
        return None, "низкий % завершённых"
    if offer["min"] < AMOUNT_MIN or offer["max"] > AMOUNT_MAX:
        return None, "лимиты вне диапазона"
    return offer, None


def good_offers(ads):
    return [o for o, _ in (check_offer(i) for i in ads) if o]


def diagnose():
    print("--- Диагностика ---")
    print(f"Настройки: способы оплаты={PAY_TYPES or 'любые'}, диапазон={AMOUNT_MIN:.0f}–{AMOUNT_MAX:.0f} {FIAT}, "
          f"мин. сделок={MIN_ORDERS}, мин. % завершённых={MIN_FINISH_RATE}")
    for label, side in (("ПОКУПКА USDT", BUY_SIDE), ("ПРОДАЖА USDT", SELL_SIDE)):
        try:
            ads = fetch_ads(side)
        except Exception as e:
            print(f"{label} (side {side}): ошибка {e}")
            continue
        reasons = {}
        for item in ads:
            _, why = check_offer(item)
            key = why or "подходит"
            reasons[key] = reasons.get(key, 0) + 1
        prices = [str(i.get("price")) for i in ads[:3]]
        print(f"{label} (side {side}): объявлений {len(ads)}; разбор: {reasons}; первые цены: {', '.join(prices)}")
        if ads:
            a = ads[0]
            print(f"  пример: цена {a.get('price')}, лимиты {a.get('minAmount')}-{a.get('maxAmount')}, "
                  f"сделок {a.get('recentOrderNum')}, завершено {a.get('recentExecuteRate')}")
    print("Проверка с другими параметрами:")
    for label, kw in (("RUB без фильтров", dict(pay=[], amount=0, fiat="RUB")),
                  ("USD без фильтров", dict(pay=[], amount=0, fiat="USD"))):
        try:
            ads = fetch_ads(BUY_SIDE, quiet=True, **kw)
            ids = {}
            for it in ads:
                for pid in it.get("payments") or []:
                    ids[pid] = ids.get(pid, 0) + 1
            top = ", ".join(f"{k}({v})" for k, v in sorted(ids.items(), key=lambda x: -x[1])[:12])
            print(f"  {label}: объявлений {len(ads)}" + (f"; ID способов оплаты: {top}" if top else ""))
        except Exception as e:
            print(f"  {label}: ошибка {e}")


def get_spread():
    buy_ads = fetch_ads(BUY_SIDE)
    sell_ads = fetch_ads(SELL_SIDE)
    buys = good_offers(buy_ads)      # у кого вы покупаете USDT -> самая низкая цена
    sells = good_offers(sell_ads)    # кому вы продаёте USDT   -> самая высокая цена
    if not buys or not sells:
        return None
    buy = min(buys, key=lambda o: o["price"])
    sell = max(sells, key=lambda o: o["price"])
    gross = (sell["price"] / buy["price"] - 1) * 100
    ids = {}
    for it in buy_ads + sell_ads:
        for pid in it.get("payments") or []:
            ids[pid] = ids.get(pid, 0) + 1
    return {"buy": buy, "sell": sell, "gross": gross, "net": gross - FEE_PERCENT, "ids": ids}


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
        f"Купить USDT: {b['price']:.2f} {FIAT} ({b['nick']}, {b['orders']} сделок, {b['rate']:.0f}%)\n"
        f"Лимит: {b['min']:.0f}–{b['max']:.0f} {FIAT}\n\n"
        f"Продать USDT: {c['price']:.2f} {FIAT} ({c['nick']}, {c['orders']} сделок, {c['rate']:.0f}%)\n"
        f"Лимит: {c['min']:.0f}–{c['max']:.0f} {FIAT}\n\n"
        f"Проверьте объявления в приложении перед сделкой: цены меняются за секунды."
    )


def check_once(last_alert):
    try:
        s = get_spread()
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else "?"
        print(f"Ошибка Bybit {code}.", end=" ")
        if code in (403, 451):
            print("Похоже, Bybit не отвечает с этого IP/сервера (блокировка региона).")
        else:
            print("Попробую позже.")
        return last_alert
    except (requests.RequestException, ValueError) as e:
        print("Ошибка сети:", e)
        return last_alert

    if s is None:
        print("Нет подходящих объявлений. Проверьте PAY_TYPES, сумму и фильтры надёжности.")
        diagnose()
        if MANUAL:
            send("🔎 Ручная проверка: подходящих объявлений не нашлось. Подробности в логе запуска на GitHub.")
        return last_alert

    print(f"{datetime.now():%H:%M:%S} купить {s['buy']['price']:.2f} / продать {s['sell']['price']:.2f} "
          f"/ спред {s['gross']:.2f}% (чистый {s['net']:.2f}%)")
    top = ", ".join(f"{k}({v})" for k, v in sorted(s["ids"].items(), key=lambda x: -x[1])[:10])
    print(f"ID способов оплаты в объявлениях: {top}")
    log_row(s)

    if MANUAL:
        send("🔎 Ручная проверка\n\n" + format_alert(s))
        return time.time()
    if s["net"] >= MIN_SPREAD and time.time() - last_alert >= COOLDOWN:
        send(format_alert(s))
        return time.time()
    return last_alert


def main():
    if not RUN_ONCE:
        send(f"✅ Наблюдатель запущен. Слежу за {ASSET}/{FIAT} на Bybit, порог {MIN_SPREAD}% чистого спреда, "
             f"диапазон {AMOUNT_MIN:.0f}–{AMOUNT_MAX:.0f} {FIAT}.")
    last_alert = 0.0
    while True:
        last_alert = check_once(last_alert)
        if RUN_ONCE:
            break
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()

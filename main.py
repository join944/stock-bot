import os
import html
import time
import requests
import feedparser
import yfinance as yf
import pandas_market_calendars as mcal

from datetime import datetime
from zoneinfo import ZoneInfo


# =====================================
# 1. 기본 설정
# =====================================

TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# us: 미국장 마감 리포트 / kr: 한국장 시세 알림
REPORT_MODE = os.environ.get("REPORT_MODE", "us").strip().lower()
FORCE_RUN = os.environ.get("FORCE_RUN") == "1"   # 휴장일 확인 건너뛰기
DRY_RUN = os.environ.get("DRY_RUN") == "1"       # 텔레그램 대신 화면 출력

HOLDINGS = {
    "KODEX 미국나스닥100": {
        "ticker": "379810.KS",
        "shares": 40,
        "index": "^NDX"
    },
    "TIGER 글로벌AI사이버보안": {
        "ticker": "418670.KS",
        "shares": 7,
        "index": "CIBR"
    }
}

FX_TICKER = "USDKRW=X"
QQQM_TICKER = "QQQM"
KOSPI_TICKER = "^KS11"

KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")


# =====================================
# 2. 거래일 확인
# =====================================

def is_trading_day(calendar_name, tz):

    today = datetime.now(tz).date()

    schedule = mcal.get_calendar(calendar_name).schedule(
        start_date=today,
        end_date=today
    )

    if schedule.empty:
        print(f"{calendar_name} 휴장일입니다: {today}")
        return False

    print(f"{calendar_name} 거래일 확인 완료: {today}")
    return True


# =====================================
# 3. 주가 데이터 수집
# =====================================

def get_history(ticker):

    data = yf.Ticker(ticker).history(
        period="10d",
        interval="1d",
        auto_adjust=False
    )

    if data.empty:
        raise ValueError(f"{ticker} 데이터 수집 실패")

    close = data["Close"].dropna()

    if len(close) < 2:
        raise ValueError(f"{ticker} 데이터 부족")

    return close


def get_change(ticker):

    close = get_history(ticker)

    previous = float(close.iloc[-2])
    current = float(close.iloc[-1])

    return (current / previous - 1) * 100


def get_quote(ticker):
    """현재가(장중이면 실시간에 가까운 값), 전일 종가, 등락률"""

    close = get_history(ticker)
    current = float(close.iloc[-1])

    try:
        last = yf.Ticker(ticker).fast_info["last_price"]
        if last:
            current = float(last)
    except Exception as e:
        print(f"{ticker} 실시간 가격 조회 실패, 일봉 사용:", e)

    # 오늘 일봉이 이미 있으면 그 전날이 전일 종가
    last_date = close.index[-1].date()
    tz = close.index[-1].tz
    today = datetime.now(tz).date() if tz else datetime.now().date()

    if last_date == today:
        previous = float(close.iloc[-2])
    else:
        previous = float(close.iloc[-1])

    change = (current / previous - 1) * 100

    return {
        "price": current,
        "previous": previous,
        "change": change
    }


# =====================================
# 4. ETF 예상 가격 계산 (미국장 마감 후)
# =====================================

def get_stock_data():

    fx_change = get_change(FX_TICKER)
    exchange_rate = float(get_history(FX_TICKER).iloc[-1])

    results = []

    for name, info in HOLDINGS.items():

        base_price = float(get_history(info["ticker"]).iloc[-1])
        index_change = get_change(info["index"])

        # 달러 기준 기초자산 변동률 × 원달러 환율 변동률
        estimated_change = (
            (1 + index_change / 100)
            * (1 + fx_change / 100)
            - 1
        ) * 100

        estimated_price = base_price * (1 + estimated_change / 100)

        # 국내 ETF 호가 단위에 맞춰 5원 단위 반올림
        estimated_price = round(estimated_price / 5) * 5

        shares = info["shares"]

        results.append({
            "name": name,
            "shares": shares,
            "base_price": base_price,
            "index_change": index_change,
            "estimated_change": estimated_change,
            "estimated_price": estimated_price,
            "estimated_value": estimated_price * shares
        })

    qqqm_close = get_history(QQQM_TICKER)

    return {
        "exchange_rate": exchange_rate,
        "fx_change": fx_change,
        "results": results,
        "qqqm_close": float(qqqm_close.iloc[-1]),
        "qqqm_change": (
            float(qqqm_close.iloc[-1]) / float(qqqm_close.iloc[-2]) - 1
        ) * 100
    }


# =====================================
# 5. 미국 증권 뉴스 수집 및 번역
# =====================================

def get_translated_news():

    url = "https://news.google.com/rss/search"

    params = {
        "q": "US stock market OR Nasdaq OR S&P 500 when:1d",
        "hl": "en-US",
        "gl": "US",
        "ceid": "US:en"
    }

    try:
        response = requests.get(
            url,
            params=params,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15
        )
        response.raise_for_status()
        feed = feedparser.parse(response.content)
        print("뉴스 수집 개수:", len(feed.entries))

    except Exception as e:
        print("뉴스 수집 오류:", e)
        return "• 뉴스 수집 실패"

    if not feed.entries:
        return "• 최신 뉴스를 가져오지 못했습니다."

    news_list = []

    for entry in feed.entries[:5]:

        original_title = html.unescape(
            entry.get("title") or "제목 없음"
        ).strip()

        translated_title = None

        try:
            result = requests.get(
                "https://api.mymemory.translated.net/get",
                params={
                    "q": original_title[:450],
                    "langpair": "en|ko"
                },
                timeout=15
            )
            result.raise_for_status()
            data = result.json()

            if str(data.get("responseStatus")) == "200":
                translated_title = (
                    data.get("responseData", {})
                    .get("translatedText")
                )
                if translated_title:
                    translated_title = html.unescape(
                        translated_title
                    ).strip()

        except Exception as e:
            print("번역 실패:", e)

        news_list.append(f"• {translated_title or original_title}")

        time.sleep(1)

    return "\n\n".join(news_list)


# =====================================
# 6. 텔레그램 메시지 구성
# =====================================

def create_us_message(stock_info, news):

    message = (
        f"📊 미국 증시 마감 리포트 ({datetime.now(KST):%m/%d %H:%M} 서울)\n"
        "━━━━━━━━━━━━━━\n\n"
        "🇺🇸 QQQM 종가\n"
        f"${stock_info['qqqm_close']:,.2f} "
        f"({stock_info['qqqm_change']:+.2f}%)\n\n"
        "💱 환율 정보\n"
        f"원달러 환율: {stock_info['exchange_rate']:,.2f}원\n"
        f"환율 변동: {stock_info['fx_change']:+.2f}%\n\n"
        "📈 보유 ETF 예상 가격 (환율 반영)\n"
        "━━━━━━━━━━━━━━\n"
    )

    for item in stock_info["results"]:

        message += (
            f"\n🔹 {item['name']}\n"
            f"보유 수량: {item['shares']}주\n"
            f"직전 국내 종가: {item['base_price']:,.0f}원\n"
            f"기초지수 등락: {item['index_change']:+.2f}%\n"
            f"예상 등락률: {item['estimated_change']:+.2f}%\n"
            f"예상 가격: {item['estimated_price']:,.0f}원\n"
            f"예상 평가금액: {item['estimated_value']:,.0f}원\n"
        )

    message += (
        "\n━━━━━━━━━━━━━━\n"
        "📰 밤사이 미국 증권 뉴스\n"
        "━━━━━━━━━━━━━━\n\n"
        f"{news}\n\n"
        "━━━━━━━━━━━━━━\n"
        "※ 예상 가격은 참고용 추정치입니다.\n"
        "※ 실제 국내 ETF 가격과 차이가 발생할 수 있습니다."
    )

    return message


def create_kr_message():

    now = datetime.now(KST)

    if now.hour < 12:
        title = "🇰🇷 한국장 개장 시세"
    elif now.hour < 15 or (now.hour == 15 and now.minute < 30):
        title = "🇰🇷 한국장 장중 시세"
    else:
        title = "🇰🇷 한국장 마감 시세"

    message = (
        f"{title} ({now:%m/%d %H:%M} 서울)\n"
        "━━━━━━━━━━━━━━\n"
    )

    total_value = 0

    for name, info in HOLDINGS.items():

        q = get_quote(info["ticker"])
        value = q["price"] * info["shares"]
        total_value += value

        message += (
            f"\n🔹 {name}\n"
            f"현재가: {q['price']:,.0f}원 ({q['change']:+.2f}%)\n"
            f"평가금액: {value:,.0f}원 ({info['shares']}주)\n"
        )

    kospi = get_quote(KOSPI_TICKER)
    fx = get_quote(FX_TICKER)

    message += (
        f"\n💰 합계 평가금액: {total_value:,.0f}원\n"
        "\n━━━━━━━━━━━━━━\n"
        f"📊 코스피: {kospi['price']:,.2f} ({kospi['change']:+.2f}%)\n"
        f"💱 원달러 환율: {fx['price']:,.2f}원 ({fx['change']:+.2f}%)\n"
        "━━━━━━━━━━━━━━\n"
        "※ 시세는 최대 20분 지연될 수 있습니다."
    )

    return message


# =====================================
# 7. 텔레그램 전송
# =====================================

def send_telegram(message):

    if DRY_RUN:
        print("----- DRY RUN -----")
        print(message)
        return

    if not TOKEN or not CHAT_ID:
        raise ValueError("텔레그램 환경변수가 설정되지 않았습니다.")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    # 텔레그램 메시지 길이 제한 대응
    for i in range(0, len(message), 3900):

        response = requests.post(
            url,
            json={"chat_id": CHAT_ID, "text": message[i:i + 3900]},
            timeout=30
        )
        response.raise_for_status()

        result = response.json()
        if not result.get("ok"):
            raise RuntimeError(f"텔레그램 전송 실패: {result}")

    print("텔레그램 전송 성공!")


# =====================================
# 8. 메인 실행
# =====================================

def run_us():

    if not FORCE_RUN and not is_trading_day("NYSE", NY):
        return

    print("ETF 데이터 수집 시작")
    stock_info = get_stock_data()

    print("뉴스 수집 시작")
    news = get_translated_news()

    send_telegram(create_us_message(stock_info, news))


def run_kr():

    if not FORCE_RUN and not is_trading_day("XKRX", KST):
        return

    send_telegram(create_kr_message())


def main():

    print("실행 모드:", REPORT_MODE)

    try:
        if REPORT_MODE == "kr":
            run_kr()
        else:
            run_us()

    except Exception as e:

        print("실행 오류:", e)

        label = "한국장 알림" if REPORT_MODE == "kr" else "미국장 마감 리포트"
        send_telegram(
            f"⚠️ {label} 오류\n\n"
            f"오류 내용: {str(e)[:1000]}"
        )


if __name__ == "__main__":
    main()

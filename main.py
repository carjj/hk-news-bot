#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Anthropic 每日中文新聞 Telegram 推送腳本
每天自動抓取 Anthropic 相關新聞，整理後推送到 Telegram
"""

import os
import sys
import re
import json
import time
import hashlib
import logging
import feedparser

# 簡體→繁體（香港用語），可選依賴；失敗則原文輸出
try:
    from opencc import OpenCC
    _CC = OpenCC('s2hk')
    def to_traditional(text):
        try:
            if not text:
                return text
            out = _CC.convert(text)
            # s2hk 的已知副作用修正
            out = out.replace('證明瞭', '證明了').replace('瞭解', '了解')
            return out
        except Exception:
            return text
except Exception:
    def to_traditional(text):
        return text


# 簡體專用字（用於判斷是否需要轉換）
_SIMPLIFIED_CHARS = set('这说国华们个时发现经济统网报导体业务员军农级产关门问题认识让给对开来还进过运动话务实义气质量应该种样务处标态图画学习书见觉')
def _has_simplified(text):
    hits = sum(1 for ch in text if ch in _SIMPLIFIED_CHARS)
    return hits >= 2
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

# 新聞全文抓取和翻譯（使用純 BeautifulSoup，唔使 newspaper3k）
from bs4 import BeautifulSoup
try:
    from deep_translator import GoogleTranslator, MyMemoryTranslator
except ImportError:
    from deep_translator import GoogleTranslator
    MyMemoryTranslator = None

# ============ 配置 ============
BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "config.env"
STATE_DIR = BASE_DIR / "state"
STATE_DIR.mkdir(exist_ok=True)
STATE_FILE = STATE_DIR / "sent.json"
LOG_FILE = BASE_DIR / "push.log"

# 香港時區
HKT = timezone(timedelta(hours=8))

# ========== 香港新聞 RSS 源（本地新聞為主）==========
HK_RSS_SOURCES = [
    # RTHK 香港電台（本地＋國際＋財經）
    "https://rthk.hk/rthk/news/rss/c_expressnews_clocal.xml",
    "https://rthk.hk/rthk/news/rss/c_expressnews_cinternational.xml",
    "https://rthk.hk/rthk/news/rss/c_expressnews_cfinance.xml",
    # Google News 香港（本地頭條）
    "https://news.google.com/rss/search?q=%E9%A6%99%E6%B8%AF&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/headlines/section/geo/Hong_Kong?hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%A6%99%E6%B8%AF+%E6%94%BF%E5%BA%9C+OR+%E7%AB%8B%E6%B3%95%E6%9C%83+OR+%E6%88%BF%E5%B1%8B&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%A6%99%E6%B8%AF+%E8%AD%A6%E6%96%B9+OR+%E6%B3%95%E9%99%A2+OR+%E4%BA%A4%E9%80%9A&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%A6%99%E6%B8%AF+%E7%B6%93%E6%BF%9F+OR+%E6%A8%93%E5%B8%82+OR+%E6%B8%AF%E8%82%A1&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%A6%99%E6%B8%AF+%E5%A4%A9%E6%B0%A3+OR+%E9%A2%B1%E9%A2%A8+OR+%E6%9A%B4%E9%9B%A8&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    # 星島頭條（100 條即時港聞，更新極頻繁）
    "https://www.stheadline.com/rss",
    # 巴士的報（港聞）
    "https://www.bastillepost.com/hongkong/feed",
    # 獨立媒體
    "https://www.inmediahk.net/full/feed",
    # Bing News 香港
    "https://www.bing.com/news/search?q=%E9%A6%99%E6%B8%AF&format=rss&setlang=zh-HK&cc=HK",
    "https://www.bing.com/news/search?q=%E9%A6%99%E6%B8%AF+%E6%96%B0%E8%81%9E&format=rss&setlang=zh-HK&cc=HK",
]

# ========== 美股新聞 RSS 源 ==========
US_RSS_SOURCES = [
    # Google News 美股（香港視角）
    "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1+%E8%B2%A1%E7%B6%93&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%81%93%E7%93%8A+%E7%B4%8D%E6%96%AF%E9%81%94%E5%85%8B+%E6%A8%99%E6%99%AE&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1+%E8%B2%A1%E5%A0%B1+OR+%E6%A5%AD%E7%B8%BE&hl=zh-HK&gl=HK&ceid=HK:zh-Hant",
    # Google News 美股（台灣繁中）
    "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1+%E8%B2%A1%E7%B6%93&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    "https://news.google.com/rss/search?q=%E9%81%93%E7%93%8A+%E7%B4%8D%E6%96%AF%E9%81%94%E5%85%8B+%E6%A8%99%E6%99%AE&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
    # Google News 美股（中國簡中）
    "https://news.google.com/rss/search?q=%E7%BE%8E%E8%82%A1+%E8%B4%A2%E7%BB%8F&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    "https://news.google.com/rss/search?q=%E9%81%93%E7%90%BC+%E7%BA%B3%E6%96%AF%E8%BE%BE%E5%85%8B+%E6%A0%87%E6%99%AE&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
    # Bing News
    "https://www.bing.com/news/search?q=%E7%BE%8E%E8%82%A1+%E8%B2%A1%E7%B6%93&format=rss&setlang=zh-HK&cc=HK",
    "https://cn.bing.com/news/search?q=%E7%BE%8E%E8%82%A1+%E8%B4%A2%E7%BB%8F&format=rss&setlang=zh-CN",
    # 華爾街見聞（常失效，保留無害）
    "https://wallstreetcn.com/rss",
    # Yahoo 財經香港（繁中，美股/指數/個股，更新極頻繁）
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=%5EDJI&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=%5EIXIC&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=NVDA&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=AAPL&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=MSFT&region=US&lang=zh-Hant-HK",
    "https://hk.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=zh-Hant-HK",
    # 中文財經（環球市場，含美股）
    "https://cn.investing.com/rss/news_25.rss",
    # 英文財經（有中文描述可用；無中文時會被篩走）
    "https://www.investing.com/rss/news_25.rss",
    "https://www.cnbc.com/id/100003114/device/rss/rss.html",
    "https://feeds.content.dowjones.io/public/rss/mw_topstories",
]

# 向後兼容別名
RSS_SOURCES = HK_RSS_SOURCES
MARKET_RSS_SOURCES = US_RSS_SOURCES

# ========== 香港新聞關鍵詞（用於判斷是否香港新聞）==========
HK_KEYWORDS = [
    '香港', '港府', '特區政府', '香港政府', '立法會', '區議會', '行政長官', '李家超',
    '警務處', '警方', '海關', '入境處', '房屋署', '房屋局', '運輸署', '教育局', '醫管局',
    '康文署', '食環署', '渠務署', '水務署', '機管局', '港鐵', '巴士', '的士', '小巴',
    '中環', '尖沙咀', '旺角', '銅鑼灣', '觀塘', '沙田', '荃灣', '屯門', '元朗', '將軍澳',
    '九龍', '新界', '港島', '大埔', '北角', '深水埗', '黃大仙', '西貢', '東涌', '青衣',
    '機場', '啟德', '西九', '北部都會區', '交椅洲', '簡約公屋', '公屋', '居屋',
    '港大', '中大', '科大', '理大', '城大', '浸大', '嶺大', '教大', '都大',
    '港元', '港幣', '恒指', '恒生指數', '港股', '港交所', '金管局', '財政司',
    '颱風', '黑雨', '暴雨', '天文台', '八號風球', '風球', '酷熱天氣',
    '高鐵', '港珠澳大橋', '深圳灣', '羅湖', '落馬洲', '蓮塘',
    '李家超', '陳國基', '財政預算案', '施政報告',
]

# 美股關鍵詞（判斷是否美股新聞）
US_KEYWORDS = [
    '美股', '美國股市', '華爾街', '道瓊斯', '道瓊', '納斯達克', '納指', '標普', '標普500',
    '標準普爾', 'S&P', 'S&P500', '道指', '羅素', '費城半導體', '費半', '那斯達克',
    '財報', '財測', '業績', '營收', '盈利', 'EPS', '美股盤前', '美股盤後',
    '聯準會', '美联储', '美聯儲', 'FOMC', '利率決議', '鮑威爾', 'Powell',
    '科技七雄', 'Magnificent Seven', 'Mag 7', 'ADR', '台積電ADR',
    'Nvidia', '輝達', '英偉達', '蘋果', 'Apple', '微軟', 'Microsoft', '谷歌', 'Google',
    'Alphabet', '亞馬遜', 'Amazon', 'Meta', '特斯拉', 'Tesla', 'AMD', '英特爾', 'Intel',
    '博通', 'Broadcom', '美光', 'Micron', '甲骨文', 'Oracle', 'Palantir', 'Netflix',
    'AI股', 'AI概念股', '芯片股', '晶片股', '半導體股',
    'VIX', '恐慌指數', '美債', '國債收益率', '十年期國債',
    '紐約交易所', 'NYSE', 'Nasdaq',
]

# 美股財經關鍵詞（用於過濾）
MARKET_KEYWORDS = [
    "美股", "美國股市", "華爾街", "道瓊斯", "道瓊", "納斯達克", "納指",
    "標普", "標準普爾", "S&P", "道指", "羅素", "費城半導體",
    "財報", "財經", "業績", "盈利", "虧損", "營收", "EPS",
    "科技股", "中概股", "阿里巴巴", "騰訊", "京東", "百度", "拼多多",
    "蘋果", "微軟", "谷歌", "亞馬遜", "特斯拉", "英偉達", "英偉達", "Nvidia", "AMD", "英特爾",
    "摩根大通", "高盛", "花旗", "美國銀行", "富國銀行",
    "原油", "黃金", "比特幣", "加密貨幣", "國際油價",
    "聯準會", "美聯儲", "利率", "升息", "降息", "鮑威爾",
    "VIX", "恐慌指數", "牛市", "熊市", "熔斷", "崩盤",
    "IPO", "上市", "退市", "併購", "收購",
]

# 中文新聞關鍵詞（用於過濾和排序）
CHINESE_KEYWORDS = [
    "人工智能", "生成式AI", "大模型", "大語言模型", "AI安全", "AI 安全", "智能體",
    "Claude", "Anthropic", "AI公司", "模型訓練", "推理",
    "股票", "股價", "財報", "財務", "營收", "虧損", "投資", "融資",
    "合作", "夥伴", "協議", "訂單", "合同", "客戶",
    "華爾街", "納斯達克", "上市", "IPO", "市值",
    "Anthropic", "ANTHROPIC",
]

# ============ 時效過濾常量 ============
MAX_NEWS_AGE_HOURS = 72  # 只保留 3 天（72 小時）內的新聞

# ============ 日誌 ============
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


def load_config():
    """加載配置文件（優先從環境變量讀取，其次從 config.env 文件）"""
    config = {}
    # 先從環境變量讀取（適用於雲端部署）
    env_keys = [
        'PUSH_CHANNEL', 'PUSH_SECRET', 'PUSH_TIME',
        'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'TELEGRAM_CHAT_IDS',
        'NEWS_COUNT_HK', 'NEWS_COUNT_US', 'NEWS_MAX_AGE_HOURS',
        # WhatsApp A
        'WHATSAPP_PROVIDER', 'WHATSAPP_PHONE', 'CALLMEBOT_APIKEY',
        # WhatsApp B
        'TWILIO_ACCOUNT_SID', 'TWILIO_AUTH_TOKEN', 'TWILIO_WHATSAPP_FROM',
        'TWILIO_WHATSAPP_TO', 'TWILIO_CONTENT_SID',
        # WhatsApp C
        'META_WHATSAPP_TOKEN', 'META_PHONE_NUMBER_ID',
        'META_TEMPLATE_NAME', 'META_TEMPLATE_LANG',
        # WhatsApp D（Green API）
        'GREENAPI_API_URL', 'GREENAPI_ID_INSTANCE', 'GREENAPI_TOKEN', 'WHATSAPP_CHAT_ID',
    ]
    for key in env_keys:
        val = os.environ.get(key)
        if val:
            config[key] = val
    
    # 再從 config.env 文件讀取（本地運行用）
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, value = line.split('=', 1)
                    key = key.strip()
                    # 環境變量已有真實值 → 優先；否則用文件值（略過佔位字串）
                    val = value.strip()
                    if key in config and config[key]:
                        continue
                    if any(ph in val for ph in ('你的', 'your_', 'YOUR_')):
                        config.setdefault(key, '')
                        continue
                    config[key] = val
    return config


def is_chinese_text(text):
    """檢測文本是否為中文（排除日文、韓文等）"""
    if not text or len(text) < 3:
        return False
    
    total = len(text)
    # 日文假名（平假名 + 片假名）
    hiragana = sum(1 for c in text if '\u3040' <= c <= '\u309f')
    katakana = sum(1 for c in text if '\u30a0' <= c <= '\u30ff')
    japanese_kana = hiragana + katakana
    
    # 韓文諺文
    korean = sum(1 for c in text if '\uac00' <= c <= '\ud7af' or '\u1100' <= c <= '\u11ff')
    
    # 中日韓統一表意文字（漢字）
    cjk = sum(1 for c in text if '\u4e00' <= c <= '\u9fff')
    
    # 判斷規則
    # 1. 如果有韓文，不是中文
    if korean > total * 0.1:
        return False
    
    # 2. 如果日文假名比例超過 5%，視為日文
    if japanese_kana > total * 0.05:
        return False
    
    # 3. 如果日文假名超過 2 個且漢字比例不高，可能是日文
    if japanese_kana >= 2 and cjk < total * 0.5:
        return False
    
    # 4. 中文判斷：漢字比例高，且沒有或很少日文假名
    chinese_ratio = cjk / total
    if chinese_ratio > 0.2 and japanese_kana == 0:
        return True
    if chinese_ratio > 0.35 and japanese_kana < total * 0.02:
        return True
    
    return False


# 強香港標記（標題必須有其一，才算香港新聞）
_HK_STRONG = [
    '香港', '本港', '港府', '特區', '特區政府', '立法會', '區議會', '行政長官', '李家超',
    '九巴', '新巴', '城巴', '港鐵', '機管局', '機場管理局', '醫管局', '醫院管理局',
    '天文台', '香港天文台', '警務處', '海關', '入境處', '運輸署', '教育局',
    '房屋局', '房屋署', '社署', '社會福利署', '金管局', '港交所', '證監會', '消委會',
    '港大', '中大', '科大', '理大', '城大', '浸大', '嶺大', '教大', '都大',
    '恒指', '恒生指數', '港股', '港元', '港幣', '啟德', '北部都會區', '簡約公屋',
    '施政報告', '財政預算案', '港車北上', '大灣區', '港澳', '中聯辦', '駐港',
    '新界', '九龍', '港島', '中環', '尖沙咀', '旺角', '銅鑼灣', '觀塘', '沙田',
    '荃灣', '屯門', '元朗', '將軍澳', '大埔', '深水埗', '黃大仙', '西貢', '東涌',
    '青衣', '北角', '跑馬燈', '馬照跑', '港隊', '香港隊',
]

# 外國新聞（即使含「機場」等詞也不算香港新聞）
_FOREIGN = ['日本', '羽田', '成田', '東京', '大阪', '首爾', '韓國', '台灣', '台北', '美國',
            '英國', '倫敦', '法國', '巴黎', '德國', '新加坡', '泰國', '曼谷', '越南',
            '馬來西亞', '印尼', '菲律賓', '澳洲', '加拿大', '印度', '中東', '歐洲']


def is_hk_news(title, summary=""):
    """判斷是否香港新聞：標題必須有強香港標記，且不能是外國新聞"""
    if any(f in title for f in _FOREIGN) and '香港' not in title and '本港' not in title:
        return False
    # 外國事件 + 香港僅為配角（如「香港警方調查英國…」）→ 排除
    if any(f in title for f in _FOREIGN) and not any(
            k in title for k in ['香港政府', '港府', '特區', '立法會', '行政長官', '本港']):
        return False
    if any(kw in title for kw in _HK_STRONG):
        return True
    # 標題無強標記 → 需全文有「香港/本港」+ 至少 2 個本地詞
    text = title + " " + summary
    if ('香港' in text or '本港' in text) and sum(1 for kw in HK_KEYWORDS if kw in text) >= 2:
        return True
    return False


_US_JUNK = ['今日我咁睇', '小編', '專欄', '專欄作家', '視野', '缸邊', '股壇', '輪證',
            '窩輪', '牛熊證', '期指', '即市', '開市', 'blog', '博客', 'talk', '直播',
            'podcast', '網誌', '日誌', '投資組合', '模擬倉', '散戶手記', '期權攻略',
            '港股', '恒指', '國指', 'A股', '滬深']


def is_us_stock_news(title, summary=""):
    """判斷是否美股新聞：要有美股元素，並排除專欄/窩輪/港股主導的內容"""
    if any(j in title for j in _US_JUNK):
        return False
    text = title + " " + summary
    has_us = any(kw in text for kw in US_KEYWORDS)
    if not has_us:
        return False
    # 標題必須有美股元素（避免港股文章順口提一句美股）
    if not any(kw in title for kw in US_KEYWORDS):
        return False
    # 純香港本地新聞 → 排除
    if ('香港' in title or '港府' in title or '本港' in title) and not any(kw in title for kw in US_KEYWORDS):
        return False
    return True


def is_anthropic_mentioned_only(title, summary=""):
    return False


def is_market_related(title, summary=""):
    return is_us_stock_news(title, summary)


def relevance_score(article):
    """
    相關度 / 質量分數
    香港新聞：本地元素越多分越高
    美股新聞：美股元素 + 財經深度
    """
    title = article.get('title', '')
    summary = article.get('summary', '')
    source = article.get('source', '')
    text = (title + " " + summary)
    title_l = title.lower()
    is_hk = article.get('track', 'hk') == 'hk'

    score = 0

    if is_hk:
        # 香港新聞：本地詞密度
        title_hits = sum(1 for kw in HK_KEYWORDS if kw in title)
        text_hits = sum(1 for kw in HK_KEYWORDS if kw in text)
        score += min(title_hits, 4) * 35
        score += min(text_hits, 6) * 8
        if '香港' in title:
            score += 30
        # 新聞類型偏好（民生/政策/交通/天氣 > 純商業推廣）
        hard_news = ['政府', '立法會', '警方', '拘捕', '判囚', '判刑', '法庭', '政策',
                     '施政報告', '預算案', '房屋', '醫院', '醫管局', '颱風', '暴雨',
                     '天文台', '交通', '港鐵', '機場', '火警', '意外', '死亡', '受傷',
                     '疫情', '流感', '教育', '大學', '就業', '失業', '通脹', '經濟增長']
        score += sum(1 for kw in hard_news if kw in title) * 12
        # 排除商業推廣 / 展覽宣傳
        soft = ['博覽會', '展覽', '推介會', '招聘會', '講座', '研討會', '頒獎', '記者會預告',
                '優惠', '折扣', '消費券', '抽獎', '開幕禮', '啟動禮']
        score -= sum(1 for kw in soft if kw in title) * 40
    else:
        # 美股新聞
        title_hits = sum(1 for kw in US_KEYWORDS if kw in title)
        score += min(title_hits, 4) * 30
        if any(k in title for k in ['美股', '道瓊', '納斯達克', '標普', '華爾街']):
            score += 35
        # 具體公司 / 數據
        import re
        if re.search(r'\d+(\.\d+)?\s*%', title):
            score += 20
        if re.search(r'\$\s?\d', title):
            score += 15
        hard = ['財報', '業績', '營收', '獲利', '虧損', '裁員', '升息', '降息', '聯準會',
                '收購', '併購', '評級', '目標價', '上市', 'IPO', '暴跌', '暴漲', '重挫', '反彈']
        score += sum(1 for kw in hard if kw in title) * 12
        soft = ['點擊', '課程', '工作坊', '投資講座', '開戶優惠', '迎新獎賞']
        score -= sum(1 for kw in soft if kw in title) * 40

    # 中文內容
    if is_chinese_text(title) or is_chinese_text(summary):
        score += 25

    # 質量加分
    if len(title) > 20:
        score += 10
    if len(title) > 40:
        score += 10
    if summary and len(summary) > 50:
        score += 15
    if summary and len(summary) > 150:
        score += 10

    # 來源質量
    hq = ['rthk', '香港電台', '香港01', 'hk01', '明報', 'mingpao', '星島', 'singtao',
          '東方日報', 'on.cc', '經濟日報', 'hket', '文匯報', 'wenweipo', '大公報',
          'ta Kung pao', '信報', 'hkej', 'now 新聞', 'nownews', '無綫新聞', 'tvb',
          '有線新聞', 'i-cable', '商台', '881903', '香港電台', 'bastille post', '巴士的報',
          'investing.com', 'bloomberg', 'reuters', 'cnbc', 'wsj', '鉅亨', 'cnyes',
          '新浪財經', '東方財富', '華爾街見聞', 'money dj', 'moneydj', 'cmoney']
    if any(q in source.lower() for q in hq):
        score += 25

    # 時效
    published = article.get('published')
    if published:
        hours_ago = (datetime.now(timezone.utc) - published).total_seconds() / 3600
        if hours_ago < 6:
            score += 20
        elif hours_ago < 24:
            score += 15
        elif hours_ago < 48:
            score += 10

    return score


_BAD_SOURCES = ['pathofdemocracy', 'blogspot', 'wordpress.com', 'medium.com', 'substack',
                'facebook.com', 'youtube.com', 'twitter.com', 'x.com', 'tiktok']


def is_high_quality_article(article, min_score=80):
    """檢查文章是否為高質量（精品）新聞"""
    title = article.get('title', '')
    summary = article.get('summary', '')
    
    # 基本檢查
    if not title or len(title) < 10:
        return False
    
    # 標題太短或太像廣告標題
    if len(title) < 15 and not any(kw in title.lower() for kw in ['anthropic', 'claude']):
        return False
    
    # 來源黑名單
    if any(b in (article.get('source', '') or '').lower() or b in (article.get('link', '') or '').lower()
           for b in _BAD_SOURCES):
        return False

    # 相關度分數必須達標
    if article.get('score', 0) < min_score:
        return False
    
    # 排除垃圾/殘缺標題
    junk_patterns = ['......', '…_', '_7x24', '快讯_', '快訊_', '首......', '首頁', '請登入', '立即下載',
                     '世界末日', '驚呼', '惊呼', '嚇親', '吓亲', '有片', '多圖', '不斷更新',
                     '血色天空', '網民熱議', '网民热议', '瘋傳', '疯传', '實試', '實測開箱',
                     'With 報新聞', '看國際財經', 'Mega News', '小編', '苟豪']
    if any(jp in title for jp in junk_patterns):
        return False
    if title.rstrip().endswith(('_', '｜', '|', '-', '—')):
        return False
    if len(title) > 60 and sum(1 for ch in title if ch in '？！?') >= 2:
        return False  # 標題農場式堆疊

    # 排除垃圾內容
    spam_keywords = ['廣告', '广告', '推廣', '推广', '優惠', '优惠', '折扣', '免費', '免费',
                     'spam', 'promo', 'discount', 'click here', '點擊這裡', '点击这里',
                     '優惠券', '抽獎', '下載app', '註冊送']
    text_lower = (title + ' ' + summary).lower()
    if any(spam in text_lower for spam in spam_keywords):
        return False
    
    return True


def resolve_google_news_url(url, timeout=10):
    """解開 Google News RSS 連結的真實 URL（跟隨重定向）"""
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                          '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-TW,zh;q=0.9,en;q=0.8',
        }
        # 跟隨重定向獲取真實 URL
        resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        real_url = resp.url
        
        # 如果是 Google News 連結，嘗試從 HTML 中提取真實連結
        if 'news.google.com' in real_url:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(resp.text, 'html.parser')
            # Google News 會在頁面中提供真實連結
            link = soup.find('a', {'href': lambda x: x and not x.startswith('https://news.google.com') if x else False})
            if link and link.get('href'):
                real_url = link['href']
        
        logger.info(f"  解開連結: {url[:50]}... → {real_url[:60]}...")
        return real_url
    except Exception as e:
        logger.warning(f"  解開連結失敗: {e}")
        return url


def fetch_google_news_summary(url, timeout=15):
    """抓取 Google News 文章頁面的摘要內容"""
    try:
        from bs4 import BeautifulSoup
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                          '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-TW,zh;q=0.9,en;q=0.8',
        }
        
        # 將 RSS 連結轉為文章頁面連結
        if '/rss/articles/' in url:
            article_url = url.replace('/rss/articles/', '/articles/')
        else:
            article_url = url
        
        resp = requests.get(article_url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        resp.encoding = 'utf-8'
        soup = BeautifulSoup(resp.content, 'html.parser')
        
        # Google News 頁面結構：尋找文章摘要
        # 嘗試多種選擇器
        content = ''
        
        # 方法 1：尋找 article 或 main 標籤
        for selector in ['article', '[role="main"]', 'main', '.article-body', '.story-content']:
            elem = soup.select_one(selector)
            if elem:
                # 移除不需要的元素
                for unwanted in elem(['script', 'style', 'nav', 'header', 'footer', 'aside', 'form', 
                                      '.advertisement', '.ad', '.social-share', '.related-articles']):
                    unwanted.decompose()
                content = elem.get_text(separator='\n', strip=True)
                if len(content) > 150:
                    break
        
        # 方法 2：尋找所有段落
        if len(content) < 150:
            paragraphs = []
            for p in soup.find_all('p'):
                text = p.get_text(strip=True)
                if len(text) > 30:
                    # 過濾廢話
                    skip = ['點擊', '訂閱', '關注', '分享', '評論', '登入', '註冊', '廣告', '版權',
                           '查看原文', '閱讀原文', '來源：', '延伸閱讀', '相關閱讀',
                           'click', 'subscribe', 'follow', 'share', 'read more', 'view full']
                    if any(s in text for s in skip):
                        continue
                    paragraphs.append(text)
            content = '\n'.join(paragraphs[:5])  # 最多 5 段
        
        # 方法 3：嘗試尋找特定的摘要區域（Google News 特有結構）
        if len(content) < 150:
            # Google News經常把摘要放在特定的 div 中
            for selector in ['div[jsname]', 'c-wiz div', '[data-ved]', '.HzCeGd', '.Y罚']:
                try:
                    elems = soup.select(selector)
                    for elem in elems:
                        text = elem.get_text(strip=True)
                        if len(text) > 100 and len(text) < 2000:
                            content = text
                            break
                    if content:
                        break
                except:
                    continue
        
        # 清理內容
        if content:
            lines = [line.strip() for line in content.split('\n') if line.strip() and len(line.strip()) > 20]
            # 過濾明顯不是正文的行
            filtered = []
            skip_keywords = ['點擊', '訂閱', '關注', '分享', '轉發', '評論', '登入', '註冊', '廣告',
                            '版權', '轉載', '來源：', '編輯：', '責編', '聲明', '免責', '推薦閱讀',
                            '查看原文', '閱讀全文', '點擊閱讀', '更多內容', '延伸閱讀',
                            'click', 'subscribe', 'follow', 'share', 'comment', 'login', 'sign up',
                            'advertisement', 'copyright', 'read more', 'view full article',
                            'Google News', '更多新聞', '相關新聞']
            for line in lines[:20]:
                if any(kw in line for kw in skip_keywords):
                    continue
                # 跳過太短的行
                if len(line) < 25:
                    continue
                filtered.append(line)
            content = '\n'.join(filtered)
        
        if content and len(content) > 100:
            logger.info(f"  ✅ 抓取 Google News 摘要: {len(content)} 字符")
            return content[:2000]
        
        return None
    except Exception as e:
        logger.warning(f"  抓取 Google News 摘要失敗: {e}")
        return None


def fetch_article_content(url, timeout=15):
    """抓取新聞全文內容（使用純 BeautifulSoup，唔使 newspaper3k）"""
    # 先嘗試解開真實 URL
    real_url = resolve_google_news_url(url, timeout)
    
    # 如果是 Google News 連結，先嘗試抓取 Google News 頁面摘要
    if 'news.google.com' in real_url:
        gnews_content = fetch_google_news_summary(real_url, timeout)
        if gnews_content and len(gnews_content) > 150:
            return gnews_content
    
    # 用 BeautifulSoup 抓取真實網站全文
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                          '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-TW,zh;q=0.9,en;q=0.8',
        }
        resp = requests.get(real_url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding
        soup = BeautifulSoup(resp.content, 'html.parser')
        
        # 移除不需要的元素
        for unwanted in soup(['script', 'style', 'nav', 'header', 'footer', 'aside', 
                              'form', 'iframe', 'noscript', '.advertisement', '.ad',
                              '.social-share', '.related-articles', '.comments']):
            unwanted.decompose()
        
        # 嘗試多種選擇器找文章主體
        content = ''
        for selector in ['article', '.article-body', '.post-content', '.entry-content', 
                         '.article-content', '.news-content', '.story-body', 'main', 
                         '.content', '#content', '.article', '.post']:
            main_content = soup.select_one(selector)
            if main_content:
                content = main_content.get_text(separator='\n', strip=True)
                if len(content) > 200:
                    break
        
        # 如果還是太短，收集所有段落
        if len(content) < 200:
            paragraphs = []
            for p in soup.find_all('p'):
                text = p.get_text(strip=True)
                if len(text) > 30:
                    # 過濾廢話
                    skip = ['點擊', '訂閱', '關注', '分享', '評論', '登入', '註冊', '廣告', '版權',
                           '查看原文', '閱讀原文', '來源：', '延伸閱讀', '相關閱讀', '更多',
                           'click', 'subscribe', 'follow', 'share', 'read more', 'view full']
                    if any(s in text for s in skip):
                        continue
                    paragraphs.append(text)
            content = '\n'.join(paragraphs[:10])  # 最多 10 段
        
        # 清理內容
        if content:
            lines = [line.strip() for line in content.split('\n') if line.strip() and len(line.strip()) > 10]
            # 過濾明顯不是正文的行
            filtered = []
            skip_keywords = ['點擊', '訂閱', '關注', '分享', '轉發', '評論', '登入', '註冊', '廣告',
                            '版權', '轉載', '來源：', '編輯：', '責編', '聲明', '免責', '推薦閱讀',
                            '查看原文', '閱讀全文', '點擊閱讀', '更多內容', '延伸閱讀', '相關新聞',
                            'click', 'subscribe', 'follow', 'share', 'comment', 'login', 'sign up',
                            'advertisement', 'copyright', 'read more', 'view full article',
                            'Google News', '更多新聞']
            for line in lines[:30]:
                if any(kw in line for kw in skip_keywords):
                    continue
                if len(line) < 25:
                    continue
                filtered.append(line)
            content = '\n'.join(filtered)
        
        if content and len(content) > 150:
            logger.info(f"  ✅ 抓取全文: {len(content)} 字符")
            return content[:3000]
    except Exception as e:
        logger.warning(f"  抓取全文失敗: {e}")
    
    # 後備：返回 None（使用 RSS 摘要）
    return None


def clean_rss_summary(summary):
    """清理 RSS 摘要（移除 HTML、多餘空白、廣告文字）"""
    if not summary:
        return None
    import re
    import html as html_lib
    # 移除 HTML 標籤
    text = re.sub(r'<[^>]+>', '', summary)
    text = html_lib.unescape(text)
    # 移除多餘空白
    text = ' '.join(text.split())
    # 移除常見廢話
    skip_phrases = ['點擊查看', '點擊閱讀', '閱讀更多', '查看更多', '關注我們', '訂閱我們',
                    '點擊收看', '延伸閱讀', '相關閱讀', '推薦閱讀',
                    'click here', 'read more', 'see more', 'follow us', 'subscribe']
    for phrase in skip_phrases:
        text = text.replace(phrase, '')
    return text.strip() if len(text.strip()) > 30 else None


def generate_summary(title, content, is_chinese, rss_summary="", source="", max_length=600):
    """
    生成新聞重點總結（中文）- 精品詳細版
    優先使用全文內容，其次使用 RSS 摘要，最後根據標題生成說明
    max_length: 最大長度（默認 600 字符，比之前更詳細）
    確保一定有內容返回！
    """
    # 確保有內容可用
    text = None
    
    # 優先使用全文
    if content and len(content) > 100:
        text = content
    # 其次使用 RSS 摘要
    elif rss_summary:
        cleaned = clean_rss_summary(rss_summary)
        if cleaned and len(cleaned) > 50:
            text = cleaned
    
    # 如果有文本內容，生成總結
    if text:
        try:
            # 增加文本長度，提取更豐富的內容
            text_for_summary = text[:2500]
            
            if is_chinese:
                # 中文新聞：提取重點段落（精品詳細版 - 提取 3-4 段）
                paragraphs = [p.strip() for p in text_for_summary.split('\n') if len(p.strip()) > 20]
                
                # 過濾廢話
                filtered = []
                skip_phrases = ['點擊', '關注', '訂閱', '轉發', '分享', '評論', '留言', '掃碼',
                              '版權', '轉載', '來源：', '編輯：', '責編', '聲明', '免責',
                              '延伸閱讀', '相關閱讀', '推薦閱讀', '更多精彩', '掃描二維碼',
                              '長按識別', '關注公眾號', '添加客服', '商務合作', '查看原文',
                              '閱讀更多', '點擊查看', '文章來源', '轉載請注明', '微信', '公眾號',
                              '訂閱我們', '訂閱我們', '關注我們', '关注我们', '下載', '下载',
                              'app', '軟件', '软件', '客服', '熱線', '热线', '電話', '电话',
                              '郵箱', '邮箱', '網址', '网址', '鏈接', '链接', '二維碼', '二维码']
                for p in paragraphs:
                    if any(skip in p for skip in skip_phrases):
                        continue
                    if len(p) < 30:
                        continue
                    # 跳過與標題太相似的（可能是重複）
                    if len(p) > 30 and (p[:20] in title or title[:20] in p):
                        continue
                    # 跳過純數字或日期行
                    if p.replace(' ', '').replace(':', '').replace('-', '').replace('/', '').isdigit():
                        continue
                    filtered.append(p)
                    # 精品版：提取 3-4 段（更詳細）
                    if len(filtered) >= 4:
                        break
                
                if filtered:
                    # 計算總長度，動態調整段落數量
                    summary = ' '.join(filtered)
                    # 如果太長，截斷到 max_length
                    if len(summary) > max_length:
                        cut = summary[:max_length]
                        # 優先在句號處截斷
                        last_period = max(cut.rfind('。'), cut.rfind('！'), cut.rfind('？'), cut.rfind('；'))
                        if last_period > max_length * 0.6:  # 至少保留 60%
                            summary = cut[:last_period + 1]
                        else:
                            # 嘗試在逗號處截斷
                            last_comma = max(cut.rfind('，'), cut.rfind('、'))
                            if last_comma > max_length * 0.7:
                                summary = cut[:last_comma + 1]
                            else:
                                summary = cut + '...'
                else:
                    # 無有效段落，使用文本前段
                    summary = text_for_summary[:max_length]
                return summary
            else:
                # 英文新聞：翻譯成中文（也增加詳細程度）
                return translate_english_summary(title, text_for_summary, max_length)
        except Exception as e:
            logger.warning(f"生成總結失敗: {e}")
    
    # 後備方案：根據標題生成說明（也更詳細）
    return generate_fallback_summary(title, is_chinese, source, detailed=True)


def translate_english_summary(title, text, max_length=600):
    """翻譯英文新聞為中文重點（精品詳細版）"""
    translated_title = None
    translated = None
    
    # 嘗試多個翻譯源
    translators = []
    if MyMemoryTranslator:
        translators.append(('MyMemory', lambda t: MyMemoryTranslator(source='en', target='zh-TW').translate(t)))
    translators.append(('Google', lambda t: GoogleTranslator(source='en', target='zh-TW').translate(t)))
    
    for name, translate_fn in translators:
        try:
            if translated_title is None:
                translated_title = translate_fn(title[:100])
                time.sleep(0.3)
            if translated is None:
                # 增加翻譯長度，獲取更詳細的內容
                translated = translate_fn(text[:1200])
            if translated_title and translated:
                logger.info(f"  ✅ 翻譯成功（{name}）")
                break
        except Exception as e:
            logger.warning(f"  翻譯失敗（{name}）: {str(e)[:50]}")
            continue
    
    if translated and translated_title:
        paragraphs = [p.strip() for p in translated.split('\n') if len(p.strip()) > 15]
        filtered = []
        for p in paragraphs:
            if len(p) < 20:
                continue
            filtered.append(p)
            # 精品版：提取 3-4 段
            if len(filtered) >= 4:
                break
        
        summary = ' '.join(filtered) if filtered else translated[:300]
        
        # 限制長度（更詳細）
        if len(summary) > max_length:
            cut = summary[:max_length]
            last_period = max(cut.rfind('。'), cut.rfind('！'), cut.rfind('？'), cut.rfind('；'), cut.rfind('.'))
            if last_period > max_length * 0.6:
                summary = cut[:last_period + 1]
            else:
                last_comma = max(cut.rfind('，'), cut.rfind('、'))
                if last_comma > max_length * 0.7:
                    summary = cut[:last_comma + 1]
                else:
                    summary = cut + '...'
        
        return f"{translated_title}。{summary}"
    else:
        # 翻譯失敗，返回英文摘要
        paragraphs = [p.strip() for p in text.split('\n') if len(p.strip()) > 30]
        eng_summary = ' '.join(paragraphs[:3])[:300]
        return f"🌐 {eng_summary}..."


def generate_fallback_summary(title, is_chinese, source="", detailed=False):
    """後備摘要（當無法抓取全文時）"""
    if is_chinese:
        return _analysis_sentence('general', 'hk')
    else:
        return f"🌐 {title[:100]} — covering Anthropic's latest developments in AI models, business, or policy."


_SOURCE_WORDS = [
                 '財經新聞', 'Financial News', '報新聞', 'Mega News', '看國際財經',
                 '經濟日報', '星島頭條', '星島日報', '頭條日報', 'am730', '晴報', '香港01',
                 'Yahoo新聞', 'Yahoo 新聞', 'Yahoo財經', 'Yahoo 財經', 'Yahoo股市',
                 'Google News', 'on.cc東網', '東網', '香港電台新聞網', 'rthk', 'RTHK','东方财富', '東方財富', '华尔街见闻', '華爾街見聞', '钜亨网', '鉅亨網', '鉅亨號', '信報網站',
                 'yahoo 財經', 'yahoo股市', 'yahoo股市', '手机新浪网', '新浪财经', '新浪財經', '財聯社', '财联社',
                 '富途牛牛', 'moomoo', 't客邦', '遠見雜誌', '香港經濟日報hket', 'etnet', 'investing.com',
                 'cmoney', '商傳媒', 'newtalk新聞', 'et today', 'ettoday', 'panews', 'mashdigi', '動區動趨',
                 'hk moneyclub', '永豐金證券', '豐雲學堂', 'techorange', '科技新報', 'it之家', '界面新聞',
                 '第一財經', '证券时报', '證券時報', '智通財經', '格隆匯', '阿斯達克', 'aastocks', '經濟通']


def _strip_source(text):
    """去掉標題/正文尾部的來源名"""
    t = text
    for w in _SOURCE_WORDS:
        t = re.sub(re.escape(w), '', t, flags=re.IGNORECASE)
    t = re.sub(r'\s*[-–|·]\s*$', '', t.strip())
    return re.sub(r'\s{2,}', ' ', t).strip()


def _clean_content_text(text):
    """清理抓取到的正文/RSS 摘要中的導航、相關新聞串、來源標籤"""
    import re
    if not text:
        return ''
    text = text.replace('\u3000', ' ').replace('\xa0', ' ')
    # 拆行，逐行過濾
    lines = [l.strip() for l in re.split(r'[\r\n]+', text)]
    kept = []
    for l in lines:
        if len(l) < 20:
            continue
        # 跳過導航/版權/推薦
        if any(k in l for k in ['點擊', '点击', '關注', '关注', '訂閱', '订阅', '轉載', '转载',
                                '版權', '版权', '聲明', '声明', '免責', '免责', '責任編輯', '责任编辑',
                                '原標題', '原标题', '相關新聞', '相关新闻', '延伸閱讀', '延伸阅读',
                                '熱門', '热门', '推薦', '推荐閱讀', '登入', '註冊', '廣告']):
            continue
        # 跳過「標題 - 來源 標題 - 來源 ...」這種相關新聞串
        if len(re.findall(r'\s[-–|]\s', l)) >= 2:
            continue
        if len(re.findall(r'(?i)(' + '|'.join(re.escape(w) for w in _SOURCE_WORDS) + ')', l)) >= 2:
            continue
        kept.append(l)
    text = ' '.join(kept)
    # 折疊空白
    text = re.sub(r'\s{2,}', ' ', text)
    return text.strip()


def _first_substantive_sentences(text, limit=2, max_len=110):
    """取前 N 句有實質內容的句子（去重複標題、去空泛句）"""
    import re
    sents = re.split(r'(?<=[。！？!?])', text)
    out = []
    for sent in sents:
        sent = sent.strip().strip('，,、；;')
        if len(sent) < 22:
            continue
        if any(k in sent for k in ['此報導關於', 'This report', '相關公司', '投資者可關注', '聲明']):
            continue
        if any(k in sent for k in ['（圖／', '(圖/', '圖／', '美聯社', '達志影像', '記者', '責任編輯']):
            continue
        if any(k in sent for k in ['以上為報導要點摘要', '本文來自', '轉載請註明']):
            continue
        # Google 反爬 / 錯誤頁
        if any(k in sent for k in ['電腦網路發出異常流量', '电脑网路发出异常流量', '異常流量', '异常流量',
                                    '系統偵測到', '系统侦测到', '請回答', '请回答', '驗證碼', '验证码',
                                    '404', '找不到頁面', '找不到页面', 'Access denied', 'Forbidden']):
            continue
        if sent.count('／') >= 2 or sent.count('|') >= 2:
            continue
        out.append(sent)
        if len(out) >= limit:
            break
    joined = ''.join(out)
    if len(joined) > max_len:
        joined = joined[:max_len].rstrip('，,、；;') + '…'
    return joined


# ============ 香港新聞：事件分類 + 影響句 ============

def hk_topic(title):
    """香港新聞主題分類"""
    t = title
    rules = [
        ('transport', ['機場', '航班', '港鐵', '巴士', '小巴', '的士', '交通', '塞車', '運輸署',
                       '高鐵', '渡輪', '隧道', '大橋', '道路', '車禍', '相撞', '港珠澳']),
        ('weather',   ['颱風', '風球', '黑雨', '暴雨', '天文台', '酷熱', '寒冷', '雷暴', '水浸',
                       '山泥傾瀉', '熱帶氣旋', '氣溫']),
        ('housing',   ['房屋', '公屋', '居屋', '簡約公屋', '租金', '樓價', '樓市', '地產', '劏房',
                       '北部都會區', '交椅洲', '土地', '賣地', '居屋攪珠']),
        ('politics',  ['立法會', '區議會', '政府', '特首', '行政長官', '施政報告', '預算案', '政策',
                       '局長', '問責', '議員', '選舉', '人大', '政制', '李家超', '政黨']),
        ('crime',     ['警方', '拘捕', '判囚', '判刑', '法庭', '法院', '罪成', '販毒', '詐騙',
                       '洗黑錢', '盜竊', '搶劫', '襲擊', '謀殺', '被捕', '落案', '海關', '掃黃']),
        ('economy',   ['經濟', 'GDP', '失業率', '通脹', '恒指', '港股', '港交所', '金管局',
                       '零售', '出口', '旅遊', '訪港', '消費', '財政', '港元', '利率']),
        ('health',    ['醫管局', '醫院', '流感', '疫情', '衞生署', '衞生防護中心', '疫苗',
                       '醫療', '病人', '急症室', '中醫', '藥物']),
        ('education', ['教育局', '學校', '大學', '中學', '小學', '幼稚園', 'DSE', '文憑試',
                       '學生', '教師', '港大', '中大', '科大']),
        ('accident',  ['火警', '爆炸', '意外', '死亡', '受傷', '昏迷', '墮樓', '墮海', '失蹤',
                       '救援', '消防', '危殆']),
        ('society',   ['社署', '扶貧', '長者', '青年', '家庭', '移民', '人口', '勞工', '最低工資',
                       '外傭', '少數族裔', '食物安全', '環境', '垃圾徵費']),
    ]
    for topic, kws in rules:
        if any(k in t for k in kws):
            return topic
    return 'general'


_HK_IMPACT = {
    'transport': "交通與運輸安排直接影響市民通勤及物流運作；若涉及機場或港鐵等關鍵基建，亦會波及旅遊與商業活動，短期內需留意替代安排及復修進度。",
    'weather':   "天氣警告影響全港上班上課安排、交通及戶外工程進度，亦牽動零售與餐飲人流；商戶與僱主需按勞工處指引調整安排。",
    'housing':   "房屋政策與樓價走勢是香港民生核心議題，直接影響市民置業負擔、租金水平及地產相關行業表現，亦是政府施政評分的關鍵指標。",
    'politics':  "政策方向會影響營商環境、公共財政分配及市民日常生活，投資者與企業需留意後續立法程序與執行細節。",
    'crime':     "治安與司法案件反映執法力度及社會秩序，判決結果亦可能影響相關行業的合規要求與營運風險。",
    'economy':   "經濟數據與港股表現互為因果，直接關係就業、消費信心及企業投資意欲，是評估香港中短期前景的核心指標。",
    'health':    "公共衞生事件影響醫療系統負荷及市民日常防護安排，若涉及傳染病擴散，或會影響經濟活動與通關安排。",
    'education': "教育政策關乎學位供應、學生升學路徑及教師人手，家長與學校需留意申請及收生安排的變動。",
    'accident':  "事故涉及人命傷亡與公共安全，相關部門通常會展開調查並檢視安全指引，同類場所或行業或面臨加強監管。",
    'society':   "民生與社會政策直接影響弱勢社群的生活保障，亦反映政府資源分配取向，需留意後續撥款與執行時間表。",
    'general':   "此為香港本地新聞，與市民日常生活及公共政策相關，宜留意後續官方公布與執行細節。",
}


def us_topic(title):
    """美股新聞主題分類（具體行業先於大盤，避免全部落入 index）"""
    t = title
    rules = [
        ('market_structure', ['延長交易', '23小時', '交易時段', '加時', '夜盤', '24小時交易',
                              '結算週期', 'T+1', '熔斷機制']),
        ('fed',     ['聯準會', '美联储', '美聯儲', 'FOMC', '利率決議', '升息', '降息', '加息',
                     '鮑威爾', 'Powell', '通脹', 'CPI', 'PCE', '非農', '就業數據', '失業率',
                     '國債', '殖利率', '債息', '縮表', '量化寬鬆']),
        ('earnings',['財報', '業績', '營收', '獲利', '每股盈餘', 'EPS', '財測', '指引', '季報',
                     '虧損', '毛利率', '淨利']),
        ('mna',     ['收購', '併購', '合併', '私有化', '入股', '分拆', '要約']),
        ('ipo',     ['IPO', '掛牌', '招股', '定價', '上市首日', '新股']),
        ('tech',    ['輝達', '英偉達', 'Nvidia', '蘋果', 'Apple', '微軟', 'Microsoft', '谷歌',
                     'Google', 'Alphabet', 'Meta', '亞馬遜', 'Amazon', '特斯拉', 'Tesla',
                     'AMD', '英特爾', 'Intel', '博通', 'Broadcom', '美光', 'Micron',
                     '甲骨文', 'Oracle', 'Palantir', 'Netflix', 'AI股', '晶片', '芯片',
                     '半導體', '科技七雄', 'Mag 7', '數據中心']),
        ('rating',  ['評級', '目標價', '上調', '下調', '分析師', '大行', '看好', '看淡',
                     '增持', '減持', '大摩', '高盛', '摩根', '美銀', '花旗', '瑞銀', '貝萊德']),
        ('commodity',['油價', '原油', '黃金', '金價', '銅價', '布倫特', 'WTI', '白銀']),
        ('index',   ['道瓊', '納斯達克', '那斯達克', '標普', 'S&P', '三大指數',
                     '費半', '羅素', '大盤', '收市', '開盤', '盤前', '盤後', '美股']),
    ]
    for topic, kws in rules:
        if any(k in t for k in kws):
            return topic
    return 'general'


_US_IMPACT = {
    'market_structure': "交易時段延長會改變流動性分布與亞太投資者的參與窗口，長遠影響美股成交量結構及券商、交易所的收入模式。",
    'index':    "三大指數走向反映資金風險偏好，若成交配合放大，趨勢延續性較高；反之則多屬技術性反彈。",
    'fed':      "利率路徑是估值分母的核心變量，官員表態與通脹數據會主導債息、美元及成長股估值的連動。",
    'earnings': "財報與指引修訂直接改寫估值假設，重點在於公司對下一季的展望及毛利率能否維持。",
    'tech':     "科技巨頭是美股升跌的主要動力，其資本開支與 AI 訂單能見度會傳導至台系及亚洲供應鏈。",
    'mna':      "併購消息反映行業整合趨勢與管理層對前景的信心，收購溢價與融資安排是判斷交易質素的關鍵。",
    'ipo':      "新股定價與首日表現反映市場胃納，亦會帶動同板塊估值重估與資金流向。",
    'rating':   "評級與目標價調整多屬滯後指標，宜配合盈利預測修訂及股價已反映程度一併判斷。",
    'commodity':"商品價格變動影響通脹預期與能源、材料板塊盈利，亦牽動航空、化工等下游成本。",
    'general':  "此為美股相關消息，需結合大盤位置、成交量與資金流向評估其持續性。",
}


def _analysis_sentence(key, track='us'):
    table = _HK_IMPACT if track == 'hk' else _US_IMPACT
    return table.get(key, table['general'])


_JUNK_STRINGS = [
    '美股US Stocks Quote', 'US Stocks Quote', '外圍新聞內容Golbal News Content',
    '外圍新聞內容Global News Content', '外圍新聞內容Golbal', '外圍新聞內容Global',
    '外圍新聞內容', 'Global News Content', 'Golbal News Content',
    '更新：', '財經新聞Financial News', '財經新聞',
    'With 報新聞', '看國際財經', 'Mega News', ' - 港聞', '- 港聞',
]


def _strip_junk(text):
    """移除 RSS 標題常見的來源尾巴與灌水字串"""
    if not text:
        return text
    t = text
    for junk in _JUNK_STRINGS:
        t = t.replace(junk, '')
    t = re.sub(r'\s*[-–|丨]\s*(?:Yahoo|Google|TVB|RTHK|星島|明報|經濟日報|CNBC|Investing).*$', '', t)
    t = re.sub(r'\s{2,}', ' ', t)
    t = re.sub(r'[\s\-–—|丨·,，、]+$', '', t)      # 清走尾巴的分隔符
    t = re.sub(r'\s*[-–—|丨]\s*[。！？]\s*$', lambda m: m.group(0)[-1:], t)
    t = re.sub(r'\s*[-–—|丨]\s*$', '', t)
    return t.strip(' 丨|-–·,，')



def _facts_from_title(title, track='us'):
    """抽取事實維度：金額/百分比/機構/人物"""
    core = _strip_source(title)
    core = re.sub(r'\s*[-–|]\s*[^-–|]{1,25}$', '', core).strip()
    core = re.sub(r'^(獨家|快訊|即時|焦點|深度|重磅|熱門|有片|多圖|不斷更新)[：:·\s]*', '', core)
    core = re.sub(r'^(【[^】]{1,14}】\s*)+', '', core).strip()
    core = re.sub(r'\s*[丨|]\s*(美股觀察|深度|分析|專欄|大行報告|即時新聞).*$', '', core).strip()
    core = _strip_junk(core)
    core = re.sub(r'\s*\(\d{2}:\d{2}\)\s*[-–]\s*\d{6,8}.*$', '', core)   # (22:16) - 20261208
    core = re.sub(r'\s*[-–]\s*\d{6,8}\s*[-–].*$', '', core)
    core = re.sub(r'\s+', ' ', core).strip(' 丨|-–')

    facts = {'core': core}
    pct = re.findall(r'\d+(?:\.\d+)?\s*%', core)
    facts['pct'] = pct[0] if pct else None
    amt = re.findall(r'\$\s?\d+(?:\.\d+)?\s*(?:billion|million|bn)?|\d+(?:\.\d+)?\s*(?:億|萬|兆|千萬|百萬)(?:港元|美元|元)?', core)
    facts['amount'] = amt[0] if amt else None
    return facts


def generate_premium_summary(article):
    """
    精華摘要引擎（香港 / 美股 雙軌）
    格式：【要點】事實 + 【影響】分析（約 100-170 字）
    """
    import re
    title = article.get('title', '') or ''
    content = article.get('summary_full', '') or ''
    rss_summary = article.get('summary', '') or ''
    track = article.get('track', 'hk')

    topic = hk_topic(title) if track == 'hk' else us_topic(title)
    facts = _facts_from_title(title, track)
    core = facts['core']

    # ---- 正文清洗 ----
    clean = _clean_content_text(content if len(content) > 120 else rss_summary)
    if clean and any(k in clean for k in ['異常流量', '异常流量', '系統偵測到', '系统侦测到',
                                          'Access denied', 'Forbidden', '404 Not Found',
                                          'Google 搜尋', 'Google 搜索', '請回答', '验证码', '驗證碼']):
        clean = ''
    if clean and _title_similarity(clean[:120], core) > 0.55:
        clean = ''
    if clean and sum(1 for w in _SOURCE_WORDS if w in clean[:300]) >= 2:
        clean = ''

    # ---- 事實：標題為主 + 正文補充標題沒有的細節 ----
    detail = []
    if facts['amount']:
        detail.append(f"涉及金額 {facts['amount']}")
    if facts['pct']:
        detail.append(f"幅度 {facts['pct']}")

    # 從正文找「標題沒有的」具體細節（帶數字或關鍵機構）
    supplement = ''
    if len(clean) >= 40:
        for seg in re.split(r'(?<=[。！？；])', clean):
            seg = seg.strip()
            if len(seg) < 25:
                continue
            if not (re.search(r'\d', seg) or any(k in seg for k in ['政府', '局', '署', '公司', '集團',
                                                                      '聯準會', '聯儲局', '指數', '港元', '美元'])):
                continue
            # 與標題重複度高 → 跳過
            if _title_similarity(seg, core) > 0.35:
                continue
            # 開頭與標題相同（同一句話）→ 跳過
            if seg[:12] and seg[:12] in core:
                continue
            # 與標題共享過多半數詞 → 跳過
            common = set(seg) & set(core)
            if len(common) / max(1, len(set(seg))) > 0.75:
                continue
            supplement = _strip_source(seg)[:88]
            break

    # 「要點」必須同標題有分別，否則冇意義 → 一律嘗試由正文補充
    _sim_with_title = _title_similarity((supplement or core)[:80], core[:80])
    if _sim_with_title > 0.55 and clean and len(clean) >= 40:
        for seg in re.split(r'(?<=[。！？；])', clean):
            seg = seg.strip()
            if len(seg) < 18:
                continue
            if _title_similarity(seg, core) > 0.60:
                continue
            if not (re.search(r'\d', seg) or len(seg) >= 30):
                continue
            supplement = _strip_source(seg)[:88]
            break

    # 要點與標題幾乎一樣 → 放寬門檻，從正文找「標題沒說」的細節
    if not supplement and clean and len(clean) >= 40:
        for seg in re.split(r'(?<=[。！？；])', clean):
            seg = seg.strip()
            if len(seg) < 18:
                continue
            if _title_similarity(seg, core) > 0.45:
                continue                      # 太似標題，唔要
            if not (re.search(r'\d', seg) or len(seg) >= 30):
                continue                      # 要有資訊量
            supplement = _strip_source(seg)[:88]
            break

    core_short = core if len(core) <= 78 else core[:76].rstrip('，,、 ') + '…'
    if supplement:
        # 正文細節更具體 → 直接採用，避免與標題重複
        fact = supplement if supplement.endswith(('。', '！', '？')) else supplement + "。"
        if detail and detail[0] not in fact:
            fact = fact[:-1] + f"（{'；'.join(detail)}）。"
    else:
        fact = core_short.rstrip('。')
        if detail:
            fact += f"（{'；'.join(detail)}）"
        fact += "。"

    analysis = _analysis_sentence(topic, track)
    # 影響句單一化修正：加入主體與領域，令每條不完全相同
    if track == 'us' and topic == 'index':
        subj = ''
        for kw, label in [('道指', '道指'), ('道瓊', '道指'), ('納斯達克', '納指'), ('那斯達克', '納指'),
                          ('標普', '標普500'), ('費半', '費城半導體指數'), ('羅素', '羅素2000')]:
            if kw in title:
                subj = label
                break
        if subj:
            analysis = f"{subj} 的走向反映資金風險偏好；若成交配合放大，趨勢延續性較高，反之多屬技術性反彈，宜同時觀察債息與美元走勢。"
    if track == 'hk' and topic == 'general':
        # 用標題關鍵詞補充
        for kws, line in [
            (['電費', '中電', '港燈', '補貼', '紓緩'], "電費補貼與紓緩措施直接減輕住戶及商戶的固定開支，措施延長有助穩定基層生活成本，但亦涉及公帑承擔。"),
            (['IPO', '集資', '上市'], "香港 IPO 市場回暖反映資金回流與企業信心改善，集資額上升亦帶動券商、會計及法律等專業服務需求。"),
            (['巴士', '九巴', '城巴', '新巴', '車禍', '相撞'], "公共交通意外涉及乘客安全與營運商責任，運輸署通常會要求提交報告並檢視安全指引，同類路線或加強監管。"),
            (['醫療', '醫院', '醫管局', '收費'], "醫療收費與服務安排直接影響市民求診負擔及公營系統負荷，改革成效需以輪候時間及急症室使用率驗證。"),
            (['北上', '港車', '大橋', '口岸', '通關'], "跨境交通便利化措施影響市民出行選擇及口岸人流，亦帶動沿線零售與旅遊消費。"),
            (['招聘', '就業', '失業', '裁員', '勞工'], "就業數據反映企業招聘意欲與經濟活力，失業率變化會影響消費信心及政府社會支出。"),
        ]:
            if any(k in title for k in kws):
                analysis = line
                break
    fact = _strip_junk(to_traditional(fact))
    fact = re.sub(r"[。！？]{2,}$", "。", fact)
    # 要點太短（資訊量不足）→ 用完整標題補足
    if len(fact) < 16 and len(core) > len(fact):
        fact = core
    if fact and fact[-1] not in "。！？":
        fact += "。"
    summary = f"【要點】{fact}\n【影響】{analysis}"
    if len(summary) > 210:
        summary = summary[:206].rstrip('，,。、') + '…。'
    return summary


def extract_company_name(title):
    """從標題提取公司名稱（排除來源名稱）"""
    # 已知公司名稱列表
    companies = ['蘋果', '微軟', '谷歌', '亞馬遜', '特斯拉', '英偉達', '輝達', 'Nvidia', 'AMD', '英特爾', 'Intel',
                 '摩根大通', '高盛', '花旗', '美國銀行', '富國銀行', '阿里巴巴', '騰訊', '京東', '百度', '拼多多',
                 '台積電', '台积电', 'Netflix', '奈飛', 'Meta', '甲骨文', 'Oracle', 'Salesforce', '思科', 'Cisco',
                 'SpaceX', '比亞迪', '阿斯麥', 'ASML', '博通', '高通', 'Qualcomm', 'Broadcom',
                 'Alphabet', '谷歌母公司', '臉書', 'Facebook', '英偉達', '輝達', '超微', '美光', 'Micron',
                 '台達電', '聯發科', '鴻海', '廣達', '華碩', '宏碁', '戴爾', '惠普', 'IBM', '思科']
    for company in companies:
        if company in title:
            return company
    
    # 排除的來源名稱（不應作為公司名）
    exclude_sources = ['Investing', 'Yahoo', 'Moomoo', 'Google', 'Bing', '新浪', '財華社', '商傳媒',
                       '鉅亨', 'MoneyDJ', 'CMoney', 'TradingView', '東方財富', '世界新聞網', '鉅亨網',
                       'PChome', 'Newtalk', 'DIGITIMES', '21財經', '華爾街見聞', '財經新聞', '新聞',
                       '快訊', '即時', '報導', '作者', '提供者', '編輯', '譯者', '來源']
    
    # 嘗試提取英文公司名（大寫開頭的詞組，排除來源名）
    import re
    matches = re.findall(r'\b[A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?\b', title)
    for match in matches:
        # 排除來源名和常見詞
        if not any(ex in match for ex in exclude_sources):
            # 確保不是常見英文詞
            if match.lower() not in ['the', 'and', 'for', 'with', 'from', 'after', 'before', 'stock', 'market', 'us', 'usa']:
                return match
    
    # 嘗試提取股票代碼（如 AAPL, MSFT, NVDA）
    ticker_match = re.findall(r'\b([A-Z]{2,5})\b', title)
    if ticker_match:
        return ticker_match[0]
    
    return "相關公司"


def detect_event_type(text):
    """檢測事件類型（Anthropic 專用：模型發布 / 融資估值 / 監管訴訟 / 企業合作 等）"""
    text_lower = text.lower()

    # 1) 監管 / 訴訟 / 禁令（優先，因為最影響公司）
    if any(kw in text for kw in ['訴訟', '诉讼', '起訴', '起诉', '控告', '索賠', '索赔', '禁令', '禁制令',
                                  '監管', '监管', '調查', '调查', '反壟斷', '反垄断', '版權', '版权',
                                  '法案', '立法', '封禁', '禁用', '審查', '审查', '國防部爭議', '倫理爭議',
                                  'lawsuit', 'sue', 'sued', 'court', 'antitrust', 'regulator',
                                  'investigation', 'ban', 'banned', 'copyright', 'legal']):
        return 'legal'

    # 2) 融資 / 估值 / IPO
    if any(kw in text for kw in ['融資', '融资', '募資', '募资', '估值', '注資', '注资', '投資', '投资',
                                  '募款', '新一輪', '新一轮', '增資', '增资', '上市', 'ipo', '市值',
                                  'raises', 'raised', 'funding', 'valuation', 'valued', 'invest',
                                  'series', 'ipo', 'capital']):
        return 'funding'

    # 3) 併購
    if any(kw in text for kw in ['收購', '收购', '併購', '并购', '合并', '合併', 'acquisition', 'acquires', 'merger']):
        return 'ma'

    # 4) 模型 / 產品發布（Claude 新版本、新功能）
    if any(kw in text for kw in ['發布', '发布', '推出', '上線', '上线', '發表', '发表',
                                  'claude opus', 'claude sonnet', 'claude haiku', 'claude code',
                                  'claude 4', 'claude 5', 'claude 3', '新模型', '大模型',
                                  '新功能', '更新', '版本', 'api', 'agent', '智能體', '智能体',
                                  'launch', 'launches', 'release', 'releases', 'unveil', 'unveils',
                                  'model', 'feature', 'update', 'upgrade']):
        return 'product'

    # 5) 合作 / 企業客戶
    if any(kw in text for kw in ['合作', '協議', '协议', '夥伴', '伙伴', '客戶', '客户', '簽約', '签约',
                                  '採用', '采用', '接入', '整合', '部署', '企業版', '企业版',
                                  'partnership', 'partner', 'deal', 'agreement', 'customer',
                                  'enterprise', 'contract', 'adopt']):
        return 'partnership'

    # 6) 營收 / 財務
    if any(kw in text for kw in ['營收', '营收', '收入', '財報', '财报', '業績', '业绩', '利潤', '利润',
                                  '虧損', '亏损', '盈利', '毛利率', '財測', '财报', '年化',
                                  'revenue', 'earnings', 'profit', 'loss', 'financial', 'arr']):
        return 'earnings'

    # 7) 人事
    if any(kw in text for kw in ['執行長', '首席执行官', '行政總裁', '創辦人', '创始人', '離職', '离职',
                                  '加入', '挖角', '人事', '任命', '辭任', '辞任', '裁員', '裁员',
                                  'ceo', 'founder', 'hire', 'hires', 'joins', 'resign', 'layoff']):
        return 'personnel'

    # 8) 分析師 / 評級
    if any(kw in text for kw in ['分析師', '分析师', '評級', '评级', '目標價', '目标价', '買入', '买入',
                                  '賣出', '卖出', 'analyst', 'rating', 'upgrade', 'downgrade', 'price target']):
        return 'analyst'

    # 9) 技術 / 研究 / 安全
    if any(kw in text for kw in ['技術', '技术', '突破', '研究', '論文', '论文', '安全', '對齊', '对齐',
                                  '可解釋', '可解释', '基準', '基准', '評測', '评测', '訓練', '训练',
                                  '推理', '算力', '晶片', '芯片', '專利', '专利',
                                  'research', 'safety', 'alignment', 'benchmark', 'training',
                                  'inference', 'compute', 'breakthrough', 'paper']):
        return 'tech'

    return 'general'


def _extract_amount(title):
    """從標題提取金額（支援美元/億/萬/十億）"""
    import re
    m = re.findall(r'\$\s?\d+(?:\.\d+)?\s*(?:billion|million|bn|m)?|\d+(?:\.\d+)?\s*(?:億|億美元|萬|萬美元|千萬|百萬|十億|美元|元)', title)
    return m[0].strip() if m else ''


def _extract_claude_model(title):
    """提取 Claude 模型代號"""
    import re
    m = re.search(r'claude\s*(?:\d+(?:\.\d+)?)?\s*(opus|sonnet|haiku)?', title, re.IGNORECASE)
    if m:
        ver = re.search(r'claude\s*([\d.]+)', title, re.IGNORECASE)
        parts = ['Claude']
        if ver:
            parts.append(ver.group(1))
        if m.group(1):
            parts.append(m.group(1).capitalize())
        return ' '.join(parts)
    return 'Claude 新模型'


def process_article(article, detailed=True):
    """處理單篇新聞：抓取全文並生成精華摘要"""
    url = article['link']
    rss_summary = article.get('summary', '')
    logger.info(f"  處理新聞: {article['title'][:50]}...")
    
    # 抓取全文
    content = fetch_article_content(url)
    
    # 存儲全文供精華摘要引擎使用
    article['summary_full'] = content[:1000] if content else ''
    
    # 使用精華摘要生成引擎
    summary = generate_premium_summary(article)
    
    article['key_points'] = summary  # 精華摘要
    article['detailed'] = detailed
    
    if summary:
        logger.info(f"    ✅ 精華摘要 ({len(summary)} 字): {summary[:100]}...")
    else:
        # 最後後備：確保一定有內容
        article['key_points'] = generate_premium_summary(article)
        logger.warning(f"    ⚠️ 使用後備精華摘要")
    
    return article


def event_family(title):
    """
    事件家族（用於去重：同一家族 + 同一主體 = 同一件事的不同報導）
    """
    t = title.lower()
    if any(k in t for k in ['ipo', '上市', '掛牌', '定價', '发行价', '發行價', '首日', '招股', 'ant ', 'ant股',
                            '敲鐘', '敲钟', '登陸納斯達克', '登陆纳斯达克', '掛牌', '市值破', '市值突破']):
        return 'ipo'
    if any(k in t for k in ['信用評級', '信用评级', '垃圾級', '垃圾级', '債券', '债券', '穆迪', '評級下調', '评级下调', 'credit rating']):
        return 'credit'
    if any(k in t for k in ['股價', '股价', '漲', '涨', '跌', '重挫', '反彈', '反弹', '收低', '收高', '收跌', '盤後', '盘后', '交易']):
        return 'price'
    if any(k in t for k in ['起訴', '起诉', '訴訟', '诉讼', '監管', '监管', '禁令', '判決', '判决', '調查', '调查', '版權', '版权']):
        return 'legal'
    if any(k in t for k in ['裁員', '裁员', '失業', '失业', '就業', '就业', '重組', '重组']):
        return 'jobs'
    if any(k in t for k in ['營收', '营收', '財報', '财报', '收入', 'arr', '財測', '业绩', '業績']):
        return 'earnings'
    if any(k in t for k in ['融資', '融资', '募資', '估值', 'valuation', 'series']):
        return 'funding'
    if any(k in t for k in ['claude code', 'claude ship', 'claude opus', 'claude sonnet', 'claude haiku',
                            '推出', '发布', '發布', '上線', '上线', '新工具', '新功能', '更新', '功能']):
        return 'product'
    if any(k in t for k in ['研究', '訪談', '访谈', '調查', '调查', '警告', '超級智能', '超级智能',
                            '黎曼', 'riemann', '數學難題', '数学难题', '證明', '证明', '解出', '破解', '論文', '论文']):
        return 'research'
    if any(k in t for k in ['訪談', '访谈', '專訪', '专访', '對話', '对话', '演講', '演讲', 'podcast']):
        return 'interview'
    if any(k in t for k in ['香港', '台灣', '台湾', '中國', '中国', '封鎖', '封锁', '禁', '開不到', '开不到',
                            '地區', '地区', '可用', '下架', '限制']):
        return 'access'
    if any(k in t for k in ['員工', '员工', '富豪', '富翁', '暴富', '薪酬', '薪資', '薪资', '股權激勵']):
        return 'wealth'
    if any(k in t for k in ['執行長', '首席', '創辦人', '创始人', 'ceo', 'amodei', '人事', '離職', '离职']):
        return 'people'
    if any(k in t for k in ['合作', '協議', '协议', '客戶', '客户', '企業', '企业', 'enterprise', 'bedrock', 'vertex']):
        return 'partnership'
    return 'general'


def extract_news_fingerprint(article):
    """
    提取新聞指紋（用於語義去重）
    基於：公司名 + 關鍵金額 + 事件類型 + 關鍵對象
    例如：「Anthropic獲美國空軍750萬美元資助」和「ANTHROPIC獲得來自AFRL的$750萬後續資金」
    都會提取出相同嘅指紋：「anthropic|估值|融資|3500億」
    """
    import re
    title = article.get('title', '').lower()
    summary = article.get('summary', '').lower()
    text = title + ' ' + summary
    
    # 標準化文本（統一簡繁體、大小寫、金額格式）
    # 統一公司名
    text = text.replace('anthropic', 'anthropic').replace('claude', 'claude')
    text = text.replace('ibm', 'ibm').replace('oracle', 'oracle').replace('intel', 'intel')
    text = text.replace('英特爾', 'intel').replace('英特尔', 'intel')
    text = text.replace('甲骨文', 'oracle')
    
    # 統一金額格式（提取數字 + 單位）
    # 將各種金額格式統一為「數字+單位」
    amount_patterns = [
        (r'(\d+(?:\.\d+)?)\s*億美元', r'\1億美元'),
        (r'(\d+(?:\.\d+)?)\s*億元', r'\1億元'),
        (r'(\d+(?:\.\d+)?)\s*萬美元', r'\1萬美元'),
        (r'(\d+(?:\.\d+)?)\s*萬元', r'\1萬元'),
        (r'\$(\d+(?:\.\d+)?)\s*million', r'\1萬美元'),
        (r'\$(\d+(?:\.\d+)?)\s*billion', r'\1億美元'),
        (r'(\d+(?:\.\d+)?)\s*百萬美元', r'\1百萬美元'),
        (r'(\d+(?:\.\d+)?)\s*千萬美元', r'\1千萬美元'),
        (r'(\d+(?:\.\d+)?)\s*萬', r'\1萬'),
        (r'(\d+(?:\.\d+)?)\s*億', r'\1億'),
        (r'(\d+(?:\.\d+)?)\s*美元', r'\1美元'),
        (r'(\d+(?:\.\d+)?)\s*元', r'\1元'),
    ]
    amounts = []
    for pattern, replacement in amount_patterns:
        matches = re.findall(pattern, text)
        amounts.extend(matches)
    # 統一金額（取最大或最常見嘅金額）
    amount_key = ''
    if amounts:
        #簡單處理：取第一個金額作為關鍵金額
        amount_key = amounts[0]
    
    # 統一機構名
    text = text.replace('美國空軍', '空軍').replace('美国空军', '空軍')
    text = text.replace('afrl', '空軍').replace('air force research laboratory', '空軍')
    text = text.replace('空軍研究實驗室', '空軍').replace('空军研究实验室', '空軍')
    text = text.replace('美國國防部', '國防部').replace('美国国防部', '国防部')
    text = text.replace('darpa', 'darpa').replace('國防高等研究計劃署', 'darpa')
    
    # 提取事件類型關鍵詞
    event_keywords = []
    event_patterns = [
        ('融資', ['融資', '融资', '募資', '估值', '注資', 'raises', 'funding', 'valuation', 'series']),
        ('訴訟', ['訴訟', '诉讼', '起訴', '起诉', '禁令', '監管', '监管', 'lawsuit', 'court', 'antitrust', 'ban']),
        ('收購', ['收購', '收购', '併購', '合并', '并购', 'acquisition', 'merger']),
        ('財報', ['財報', '财报', '營收', '营收', '收入', 'earnings', 'revenue', 'arr']),
        ('產品', ['發布', '发布', '推出', '上線', '上线', 'launch', 'release', 'unveil', '新模型']),
        ('合作', ['合作', '協議', '协议', '客戶', '客户', 'partnership', 'deal', 'agreement', 'enterprise']),
        ('技術', ['技術', '技术', '突破', '研究', '安全', 'safety', 'alignment', 'benchmark', 'model']),
        ('人事', ['執行長', '創辦人', 'ceo', 'hire', '離職', '人事']),
    ]
    for event_type, keywords in event_patterns:
        if any(kw in text for kw in keywords):
            event_keywords.append(event_type)
            break  # 只取第一個匹配嘅事件類型
    
    # 提取關鍵對象（公司名、機構名）
    entities = []
    company_keywords = ['anthropic', 'openai', 'chatgpt', '谷歌', 'google', '微軟', 'microsoft',
                        'meta', '亞馬遜', 'amazon', 'aws', '輝達', 'nvidia', '英偉達',
                        '蘋果', 'apple', 'xai', 'grok', 'deepmind', 'deepseek', '百度', '騰訊',
                        'mistral', 'cohere', 'perplexity', 'cursor', 'github', 'snowflake', 'palantir']
    for comp in company_keywords:
        if comp in text:
            entities.append(comp)
    
    gov_keywords = ['國防部', '国防部', 'pentagon', 'darpa', '美國政府', '美國國會', '國會', '監管機構', 'sec']
    for gov in gov_keywords:
        if gov in text:
            entities.append(gov)
            break
    
    # 提取主題關鍵詞（AI 相關）
    topic_keywords = []
    quantum_topics = ['claude code', 'claude opus', 'claude sonnet', 'claude haiku',
                      '企業版', '企业版', 'enterprise', 'api', 'agent', '智能體', '智能体',
                      '模型訓練', '模型训练', 'ai安全', 'ai 安全', 'ai safety', '對齊', '对齐', 'alignment',
                      '版權', '版权', 'copyright', '國防部', '国防部', 'pentagon', '估值', 'valuation',
                      '融資', '融资', 'funding', '營收', '营收', 'revenue', '大模型']
    for topic in quantum_topics:
        if topic in text:
            topic_keywords.append(topic)
    
    # 組合指紋（排序確保一致性）
    fingerprint_parts = []
    if amount_key:
        fingerprint_parts.append(f"amt:{amount_key}")
    if event_keywords:
        fingerprint_parts.append(f"evt:{event_keywords[0]}")
    # 只取前 2 個實體（避免指紋太長）
    for ent in sorted(set(entities))[:2]:
        fingerprint_parts.append(f"ent:{ent}")
    for topic in sorted(set(topic_keywords))[:1]:  # 只取第一個主題
        fingerprint_parts.append(f"top:{topic}")
    
    fingerprint = '|'.join(sorted(fingerprint_parts))
    
    # 如果指紋太短（信息不足），使用標題嘅簡化版本
    if len(fingerprint_parts) < 2:
        # 使用標題中嘅關鍵詞組合作為備用指紋
        title_words = re.findall(r'[a-zA-Z]+|[\u4e00-\u9fff]+', title)
        # 過濾常見詞
        stop_words = ['the', 'a', 'an', 'and', 'or', 'with', 'for', 'to', 'of', 'in', 'on', 'at', 'by',
                      '與', '和', '及', '與', '在', '為', '了', '是', '有', '個', '該', '這', '這個',
                      '最新', '今日', '昨日', '新聞', '報導', '消息', '表示', '宣布', '週', '月', '日']
        keywords = [w for w in title_words if len(w) > 1 and w.lower() not in stop_words]
        fingerprint = 'kw:' + '|'.join(sorted(keywords[:5]))
    
    return fingerprint


def _title_bigrams(title):
    """把標題切成字符二元組（中英文都適用），用於標題相似度比對"""
    import re
    t = title.lower()
    # 去掉來源後綴（" - 鉅亨網"）
    t = re.sub(r'\s[-–|]\s[^-–|]{1,20}$', '', t)
    # 只保留中英文字母、數字
    t = re.sub(r'[^a-z0-9\u4e00-\u9fff]+', '', t)
    if len(t) < 2:
        return set()
    return {t[i:i+2] for i in range(len(t) - 1)}


def _title_similarity(t1, t2):
    """標題相似度（二元組 Jaccard，0~1）"""
    b1, b2 = _title_bigrams(t1), _title_bigrams(t2)
    if not b1 or not b2:
        return 0.0
    return len(b1 & b2) / len(b1 | b2)


# 事件「錨點」詞：同一事件嘅不同報導通常共享同一組錨點（新產品名、金額、機構）
def _event_anchors(title):
    """提取事件錨點（獨特產品名 / 金額 / 專有名詞）"""
    import re
    t = title.lower()
    anchors = set()
    # 專有英文產品名（如 Claude Ship / Claude Code / Opus 4.5）
    for m in re.findall(r'(claude\s*[a-z][a-z0-9]*)', t):
        anchors.add(m.replace(' ', ''))
    # 金額
    for m in re.findall(r'\d+(?:\.\d+)?\s*(?:億|萬|千萬|百萬|billion|million|bn|m)?\s*(?:美元|元|美金)?', t):
        if len(m) > 1:
            anchors.add(m.strip())
    # 大寫專名（連續 2+ 字母嘅英文詞，長度 > 3）
    for m in re.findall(r'\b[a-z]{4,}\b', t):
        if m not in ('anthropic', 'claude', 'with', 'from', 'this', 'that', 'will', 'been', 'over', 'more'):
            anchors.add(m)
    return anchors


# 事件錨點詞表：同一事件的不同報導通常共享這些詞
_EVENT_ANCHOR_WORDS = [
    'claude ship', 'claude code', 'claude opus', 'claude sonnet', 'claude haiku', 'claude max',
    'claude pro', 'claude team', 'claude enterprise', 'bedrock', 'vertex',
    'ipo', '上市', '掛牌', '首日', '定價', '招股',
    '裁員', '重組', '訴訟', '起訴', '禁令', '版權', '判決',
    '超級智能', '超級ai', 'agi', '對齊', '安全研究', '失業',
    '黎曼', 'riemann', '黎曼猜想', '數學難題', '證明黎曼',
    '黃仁勳', '輝達', '英偉達', 'nvidia', 'openai', 'chatgpt', '谷歌', '微軟', '亞馬遜',
    '營收', '財報', '估值', '融資', '評級', '目標價', '做空', '財測',
]


def _event_anchors(title):
    """提取事件錨點（獨特產品名 / 事件詞 / 關鍵數字）"""
    import re
    t = title.lower()
    anchors = set()

    # 1) 產品名（claude xxx）
    for m in re.findall(r'claude\s*[a-z][a-z0-9]*', t):
        anchors.add(m.replace(' ', ''))

    # 2) 事件詞表
    for w in _EVENT_ANCHOR_WORDS:
        if w in t:
            anchors.add(w)

    # 3) 金額 / 百分比
    for m in re.findall(r'\d+(?:\.\d+)?\s*(?:%|億|萬|千萬|百萬|兆|billion|million|bn)', t):
        anchors.add(m.strip())

    return anchors


def deduplicate_articles(articles, similarity_threshold=0.7, title_threshold=0.42):
    """
    智能去重（三層）
      第 1 層：新聞指紋相似度（公司 + 金額 + 事件類型 + 對象 + 主題）
      第 2 層：標題二元組相似度（同一事件不同媒體，標題高度相似）
      第 3 層：事件錨點重合（共享 ≥2 個獨特產品名/事件詞即視為同一事件）
    """
    if not articles:
        return articles

    kept = []          # [(fp_parts, title, anchors)]
    unique_articles = []
    dup = 0

    sorted_articles = sorted(
        articles,
        key=lambda x: (x.get('score', 0),
                       x.get('published', datetime.min.replace(tzinfo=timezone.utc))),
        reverse=True
    )

    for article in sorted_articles:
        fp = extract_news_fingerprint(article)
        fp_parts = set(fp.split('|'))
        title = article.get('title', '')
        anchors = _event_anchors(title)
        fam = event_family(title)
        published = article.get('published', datetime.min.replace(tzinfo=timezone.utc))

        is_dup = False
        for seen_fp, seen_title, seen_anchors, seen_meta in kept:
            # 第 1 層
            if fp_parts and seen_fp:
                sim = len(fp_parts & seen_fp) / max(len(fp_parts), len(seen_fp))
                if sim >= similarity_threshold:
                    is_dup = True
                    break
            # 第 2 層
            t_sim = _title_similarity(title, seen_title)
            if t_sim >= title_threshold:
                is_dup = True
                break
            # 第 3 層：錨點重合
            shared = anchors & seen_anchors
            specific = {a for a in shared if len(a) >= 6 or re.search(r'[\u4e00-\u9fff]', a)}
            if len(specific) >= 2 or (len(specific) >= 1 and t_sim >= 0.25):
                is_dup = True
                break

            # 第 4 層：同一事件家族 + 同一主體（時間窗內視為同一件事）
            seen_family = seen_meta['family']
            if fam != 'general' and fam == seen_family:
                hrs = abs((published - seen_meta['published']).total_seconds()) / 3600
                window = 30 if fam == 'price' else (24 * 7 if fam == 'ipo' else 24 * 3)
                if hrs <= window:
                    is_dup = True
                    break

        if is_dup:
            dup += 1
            logger.debug(f"   🔄 去重：跳過「{title[:45]}」")
            continue

        kept.append((fp_parts, title, anchors, {'family': fam, 'published': published}))
        unique_articles.append(article)

    if dup:
        logger.info(f"   🔄 智能去重：已過濾 {dup} 條重複新聞，保留 {len(unique_articles)} 條獨特新聞")

    unique_articles.sort(key=lambda x: x.get('published', datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return unique_articles


def fetch_from_sources(sources, filter_func, max_results=10, is_chinese_only=True, 
                       quality_filter=True, min_score=80, sort_by='time',
                       max_age_hours=72, enable_dedup=True, chinese_priority=True):
    """
    從指定 RSS 源抓取新聞並過濾
    quality_filter=True 時只保留高質量文章
    sort_by: 'time' 按時間排序, 'score' 按質量分數排序, 'hybrid' 混合排序
    max_age_hours: 只保留最近 N 小時內的新聞（預設 72 小時 = 3 天）
    """
    all_articles = []
    seen_urls = set()
    seen_titles = set()
    now_utc = datetime.now(timezone.utc)
    cutoff_time = now_utc - timedelta(hours=max_age_hours)

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }

    for rss_url in sources:
        try:
            logger.info(f"抓取 RSS: {rss_url[:80]}...")
            resp = requests.get(rss_url, headers=headers, timeout=15)
            resp.raise_for_status()

            feed = feedparser.parse(resp.content)

            for entry in feed.entries[:20]:  # 每個源最多取20條（增加抓取量以獲得更多精品）
                import re
                import html as html_lib
                title = entry.get('title', '').strip()
                link = entry.get('link', '').strip()
                
                # 嘗試多種方式獲取摘要
                summary = ''
                if hasattr(entry, 'content') and entry.content:
                    summary = entry.content[0].get('value', '')
                if not summary:
                    summary = entry.get('summary', '') or entry.get('description', '')
                
                # 清理 HTML 標籤和實體
                summary = re.sub(r'<[^>]+>', ' ', summary).strip()
                summary = html_lib.unescape(summary)
                summary = ' '.join(summary.split())
                
                title = html_lib.unescape(title)
                # 清理標題中冗餘的作者/來源後綴
                title = re.sub(r'\s*作者\s*.*$', '', title)
                title = re.sub(r'\s*-\s*Investing\.com.*$', '', title)
                title = re.sub(r'\s*\|\s*.*$', '', title)
                title = re.sub(r'\s*-\s*[A-Z][a-zA-Z]+\s*$', '', title)
                title = _strip_junk(title)          # 清走「美股 US Stocks Quote」等灌水尾巴
                title = re.sub(r'\s+', ' ', title).strip()
                published = entry.get('published_parsed') or entry.get('updated_parsed')

                if published:
                    pub_time = datetime(*published[:6], tzinfo=timezone.utc)
                else:
                    pub_time = datetime.now(timezone.utc)

                # 去重
                title_hash = hashlib.md5(title.encode()).hexdigest()[:10]
                if link in seen_urls or title_hash in seen_titles:
                    continue
                seen_urls.add(link)
                seen_titles.add(title_hash)

                # 過濾：使用傳入的過濾函數
                if not filter_func(title, summary):
                    continue

                # 太短的標題（如「英偉達最新回應」）資訊量不足 → 略過
                if not title or len(title) < 12:
                    continue

                # 判斷是否中文
                article_is_chinese = is_chinese_text(title) or is_chinese_text(summary)
                
                # 如果只需要中文，過濾掉非中文
                if is_chinese_only and not article_is_chinese:
                    continue

                article = {
                    'title': title,
                    'link': link,
                    'summary': summary[:800] if summary else '',  # 增加摘要長度
                    'source': entry.get('source', {}).get('title', 'Google News') if hasattr(entry.get('source', {}), 'get') else str(entry.get('source', 'Google News')),
                    'published': pub_time,
                    'published_str': pub_time.astimezone(HKT).strftime('%Y-%m-%d %H:%M'),
                    'is_chinese': article_is_chinese,
                    'score': 0
                }
                article['score'] = relevance_score(article)
                
                # ========== 時效過濾：只保留最近 N 小時內的新聞 ==========
                if pub_time < cutoff_time:
                    # 超過時效，跳過
                    continue
                
                # 計算新聞時效（小時）
                article['age_hours'] = (now_utc - pub_time).total_seconds() / 3600
                
                # 質量過濾（只保留精品）
                if quality_filter and not is_high_quality_article(article, min_score=min_score):
                    continue
                
                all_articles.append(article)

        except Exception as e:
            logger.warning(f"抓取失敗 {rss_url[:60]}: {e}")
            continue

    # 中文優先：中文文章加分，確保中文排在英文前
    if chinese_priority:
        for a in all_articles:
            if a.get('is_chinese'):
                a['score'] = a.get('score', 0) + 60

    # 排序
    if sort_by == 'score':
        # 按質量分數排序（最高質量在前）
        all_articles.sort(key=lambda x: (x['score'], x['published']), reverse=True)
    elif sort_by == 'hybrid':
        # 混合排序：質量分數 60% + 時效性 40%
        now = datetime.now(timezone.utc)
        for a in all_articles:
            hours_ago = (now - a['published']).total_seconds() / 3600
            time_score = max(0, 100 - hours_ago * 2)  # 每小時減 2 分
            a['hybrid_score'] = a['score'] * 0.6 + time_score * 0.4
        all_articles.sort(key=lambda x: x.get('hybrid_score', 0), reverse=True)
    else:
        # 默認按時間排序（最新的在前），時間相同按質量
        all_articles.sort(key=lambda x: (x['published'], x['score']), reverse=True)
    
    # ========== 智能去重：基於新聞指紋去除重複新聞 ==========
    if enable_dedup and len(all_articles) > 1:
        original_count = len(all_articles)
        all_articles = deduplicate_articles(all_articles, similarity_threshold=0.6)
        if len(all_articles) < original_count:
            logger.info(f"   🔄 智能去重：{original_count} 條 → {len(all_articles)} 條（已去除 {original_count - len(all_articles)} 條重複）")
    
    # 如果 max_results 為 None，返回所有文章
    if max_results is None:
        return all_articles, len(all_articles)
    
    return all_articles[:max_results], len(all_articles)


def _translate_title_if_en(title):
    """英文標題→中文（有 deep-translator 才做，失敗則原樣）"""
    try:
        from deep_translator import GoogleTranslator
        out = GoogleTranslator(source='en', target='zh-TW').translate(title[:400])
        return out or title
    except Exception:
        return title


def fetch_news(hk_count=10, us_count=10, max_age_hours=None, state=None, skip_pushed=True):
    """
    抓取：香港新聞 10 條 + 美股新聞 10 條（中文、精品、去重）

    返回：(hk_articles, us_articles, stats)
    """
    import re
    if max_age_hours is None:
        max_age_hours = MAX_NEWS_AGE_HOURS

    logger.info("=" * 54)
    logger.info(f"開始抓取：香港新聞 {hk_count} 條 + 美股新聞 {us_count} 條（中文為主）")
    if skip_pushed:
        logger.info("🚫 跳過已推送過的新聞（只發新的）")
    logger.info(f"⏰ 時效：只保留 {max_age_hours} 小時（{max_age_hours//24} 天）內")
    logger.info("=" * 54)

    # ---------- 香港新聞 ----------
    logger.info("🇭🇰 抓取香港新聞...")
    hk_all, hk_total = fetch_from_sources(
        HK_RSS_SOURCES, is_hk_news,
        max_results=None, is_chinese_only=True, quality_filter=True,
        min_score=60, sort_by='hybrid', max_age_hours=max_age_hours,
        enable_dedup=True, chinese_priority=True
    )
    for a in hk_all:
        a['track'] = 'hk'
        a['is_anthropic_article'] = False
    logger.info(f"🇭🇰 香港新聞：抓取 {hk_total} 條 → 過濾去重後 {len(hk_all)} 條")

    # ---------- 美股新聞 ----------
    logger.info("🇺🇸 抓取美股新聞...")
    us_all, us_total = fetch_from_sources(
        US_RSS_SOURCES, is_us_stock_news,
        max_results=None, is_chinese_only=True, quality_filter=True,
        min_score=60, sort_by='hybrid', max_age_hours=max_age_hours,
        enable_dedup=True, chinese_priority=True
    )
    for a in us_all:
        a['track'] = 'us'
        a['is_anthropic_article'] = False
    logger.info(f"🇺🇸 美股新聞：抓取 {us_total} 條 → 過濾去重後 {len(us_all)} 條")

    # ---------- 保證有 10 條：不足時放寬 ----------
    if len(hk_all) < hk_count:
        logger.warning(f"⚠️  香港新聞只有 {len(hk_all)} 條，放寬條件補足...")
        extra, _ = fetch_from_sources(
            HK_RSS_SOURCES, is_hk_news,
            max_results=None, is_chinese_only=True, quality_filter=False,
            min_score=0, sort_by='hybrid', max_age_hours=max_age_hours,
            enable_dedup=True, chinese_priority=True
        )
        for a in extra:
            a['track'] = 'hk'
            a['is_anthropic_article'] = False
        merged = deduplicate_articles(hk_all + extra, similarity_threshold=0.7, title_threshold=0.42)
        hk_all = merged[:max(hk_count, len(hk_all))] if len(merged) >= hk_count else merged
    if len(us_all) < us_count:
        logger.warning(f"⚠️  美股新聞只有 {len(us_all)} 條，放寬條件補足...")
        extra, _ = fetch_from_sources(
            US_RSS_SOURCES, is_us_stock_news,
            max_results=None, is_chinese_only=True, quality_filter=False,
            min_score=0, sort_by='hybrid', max_age_hours=max_age_hours,
            enable_dedup=True, chinese_priority=True
        )
        for a in extra:
            a['track'] = 'us'
            a['is_anthropic_article'] = False
        merged = deduplicate_articles(us_all + extra, similarity_threshold=0.7, title_threshold=0.42)
        us_all = merged[:max(us_count, len(us_all))] if len(merged) >= us_count else merged

    # ---------- 跳過已推送過的新聞 ----------
    if skip_pushed and state is not None:
        hk_fresh, hk_dup_n = filter_already_pushed(hk_all, state)
        us_fresh, us_dup_n = filter_already_pushed(us_all, state)
        logger.info(f"🚫 已推送過：香港 {hk_dup_n} 條、美股 {us_dup_n} 條 → 跳過")
        hk_all, us_all = hk_fresh, us_fresh

    hk_sel = hk_all[:hk_count]
    us_sel = us_all[:us_count]

    # ---------- 抓全文 + 精華摘要 ----------
    processed = {}
    if hk_sel or us_sel:
        todo = hk_sel + us_sel
        logger.info(f"📝 抓取全文並生成精華摘要（共 {len(todo)} 條）...")
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(process_article, a, True): a for a in todo}
            for fut in as_completed(futs):
                art = futs[fut]
                try:
                    res = fut.result(timeout=45)
                except Exception as e:
                    logger.warning(f"處理失敗 {art['title'][:32]}: {e}")
                    art['key_points'] = generate_premium_summary(art)
                    res = art
                processed[id(art)] = res

    hk_out = [processed.get(id(a), a) for a in hk_sel]
    us_out = [processed.get(id(a), a) for a in us_sel]

    # 未被選中的候選 → 不永久標記，留待下次仍有機會被選中
    # （之前會標記 seen_only，導致新聞被「靜靜吃掉」，之後永遠不會推送）
    leftovers = []

    # 候補：該區不足 10 條時，列出其他值得一看的標題（只列標題，不生成摘要）
    def _more(sel, pool, limit=8):
        used = {_article_key(a) for a in sel}
        out = []
        for a in pool:
            if _article_key(a) in used:
                continue
            t = _strip_junk(a.get('title', '')).strip()
            if not t or len(t) < 8:
                continue
            out.append(t[:60])
            if len(out) >= limit:
                break
        return out

    stats = {
        'hk_total': hk_total,
        'us_total': us_total,
        'hk_selected': len(hk_out),
        'us_selected': len(us_out),
        '_leftovers': leftovers,
        '_more_hk': _more(hk_out, hk_all) if len(hk_out) < 10 else [],
        '_more_us': _more(us_out, us_all) if len(us_out) < 10 else [],
    }
    logger.info(f"✅ 完成：香港 {len(hk_out)} 條 | 美股 {len(us_out)} 條")
    return hk_out, us_out, stats


STATE_RETENTION_DAYS = 7          # 推送記錄保留 7 天
PUSHED_TITLE_SIM = 0.62           # 標題相似度 ≥ 此值 → 視為已推送過


def load_last_state():
    """加載推送狀態"""
    default = {"last_push_time": None, "pushed_links": [], "pushed_titles": [],
               "history": []}
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, 'r', encoding='utf-8') as f:
                st = json.load(f)
            for k, v in default.items():
                st.setdefault(k, v)
            return st
        except Exception:
            pass
    return default


def save_state(state):
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _article_key(article):
    """穩定識別：連結優先，否則標題 hash"""
    link = (article.get('link') or '').strip()
    if link:
        return 'L:' + hashlib.md5(link.encode()).hexdigest()[:16]
    return 'T:' + hashlib.md5((article.get('title') or '').encode()).hexdigest()[:16]


def write_run_report(data):
    """把本次執行結果寫入 state/last_run.json（由 workflow commit，方便追查）"""
    try:
        path = STATE_DIR / "last_run.json"
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"寫入執行報告失敗: {e}")


def prune_state(state):
    """清理 7 天前的推送記錄"""
    cutoff = datetime.now(timezone.utc) - timedelta(days=STATE_RETENTION_DAYS)
    hist = []
    for h in state.get('history', []):
        try:
            ts = datetime.fromisoformat(h.get('ts'))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts >= cutoff:
                hist.append(h)
        except Exception:
            continue
    state['history'] = hist
    # 由 history 重建索引
    state['pushed_links'] = [h['key'] for h in hist if h.get('key')]
    state['pushed_titles'] = [h['title'] for h in hist if h.get('title')]
    return state


def filter_already_pushed(articles, state):
    """
    過濾掉之前已推送過的新聞（連結 key + 標題相似度雙重比對）
    返回：(新文章, 已推送數)
    """
    pushed_keys = set(state.get('pushed_links', []) or [])
    pushed_titles = list(state.get('pushed_titles', []) or [])

    fresh, skipped = [], 0
    for a in articles:
        if _article_key(a) in pushed_keys:
            skipped += 1
            continue
        title = a.get('title', '')
        dup = False
        for pt in pushed_titles:
            if _title_similarity(title, pt) >= PUSHED_TITLE_SIM:
                dup = True
                break
        if dup:
            skipped += 1
            continue
        fresh.append(a)
    return fresh, skipped


def record_pushed(state, articles):
    """把本次推送的新聞寫入歷史"""
    now = datetime.now(timezone.utc).isoformat()
    for a in articles:
        state['history'].append({
            'ts': now,
            'key': _article_key(a),
            'title': a.get('title', ''),
            'track': a.get('track', ''),
        })
    state['last_push_time'] = datetime.now(HKT).isoformat()
    return prune_state(state)


def format_article(index, article, quality_badge=""):
    """格式化單條新聞 - 顯示精華摘要，不顯示連結（統一繁體）"""
    article = dict(article)
    article['title'] = to_traditional(article.get('title', ''))

    source = article.get('source', '新聞')
    # 截短來源名稱
    if len(source) > 25:
        source = source[:22] + "..."
    time_str = article['published_str']
    
    lines = []
    # 標題（粗體 +質量標記）
    clean_title = _strip_source(article['title'])
    clean_title = re.sub(r'\s*[-–|]\s*[^-–|]{1,25}$', '', clean_title).strip()
    lines.append(f"*{index}. {clean_title}*{quality_badge}")
    
    # 精華摘要（自動生成）- 核心內容！
    key_points = article.get('key_points')
    if key_points:
        # 清理多餘空白
        key_points = re.sub(r'[ \t]+', ' ', key_points)
        key_points = re.sub(r'\n\s*', '\n', key_points).strip()
        # 確保有實質內容（至少 50 字）
        if len(key_points) < 50:
            # 太短則補充
            key_points = generate_premium_summary(article)
        # 限制長度（最多 600 字符）
        if len(key_points) > 600:
            key_points = key_points[:600] + "..."
        # 多行摘要（【要點】/【影響】）→ 每行獨立縮進
        kp = key_points.replace('\n', '\n   ')
        lines.append(f"   ⭐ *精華*：{kp}")
    elif article.get('summary'):
        # 後備：使用 RSS 摘要並擴展
        summary = ' '.join(article['summary'].split())
        if len(summary) < 50:
            summary = generate_premium_summary(article)
        else:
            summary = summary[:500]
        lines.append(f"   ⭐ *精華*：{summary}")
    else:
        # 最後後備：一定生成精華摘要
        summary = generate_premium_summary(article)
        lines.append(f"   ⭐ *精華*：{summary}")
    
    # 時間和來源（無連結）
    lines.append(f"   🕐 {time_str} | 📰 {source}")
    lines.append("")
    return "\n".join(lines)


def _hko_weather():
    """香港天文台即時天氣（可選）"""
    try:
        r = requests.get("https://data.weather.gov.hk/weatherAPI/opendata/weather.php",
                         params={'dataType': 'rhrread', 'lang': 'tc'}, timeout=8)
        d = r.json()
        temps = d.get('temperature', {}).get('data', [])
        hko = next((t for t in temps if t.get('place') == '香港天文台'), temps[0] if temps else None)
        warn = d.get('warningMessage', '') or ''
        if isinstance(warn, list):
            warn = '、'.join(str(x) for x in warn)
        s = ""
        if hko:
            s = f"🌡️ 天文台氣溫 {hko.get('value')}°C"
        if warn:
            s += f" ｜ ⚠️ {warn[:40]}"
        return s or None
    except Exception:
        return None


def _hsi_quote():
    """恒生指數（Yahoo Finance ^HSI）"""
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5EHSI",
                         params={'range': '5d', 'interval': '1d'},
                         headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
        m = r.json()['chart']['result'][0]['meta']
        p = m.get('regularMarketPrice', 0)
        cp = m.get('regularMarketChangePercent', 0)
        prev = p / (1 + cp / 100) if cp else p
        ch = p - prev
        em = "📈" if ch >= 0 else "📉"
        return f"{p:,.2f} {em} {'+' if ch>=0 else ''}{ch:,.2f} ({'+' if cp>=0 else ''}{cp:.2f}%)"
    except Exception:
        return None


def _sp500_quote():
    """標普500（Yahoo ^GSPC）"""
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC",
                         params={'range': '5d', 'interval': '1d'},
                         headers={'User-Agent': 'Mozilla/5.0'}, timeout=8)
        m = r.json()['chart']['result'][0]['meta']
        p = m.get('regularMarketPrice', 0)
        cp = m.get('regularMarketChangePercent', 0)
        prev = p / (1 + cp / 100) if cp else p
        ch = p - prev
        em = "📈" if ch >= 0 else "📉"
        return f"{p:,.2f} {em} {'+' if ch>=0 else ''}{ch:,.2f} ({'+' if cp>=0 else ''}{cp:.2f}%)"
    except Exception:
        return None


def format_telegram_message(hk_articles, us_articles, stats=None):
    """格式化 Telegram 消息：🇭🇰 香港新聞 10 條 + 🇺🇸 美股新聞 10 條"""
    stats = stats or {}
    now = datetime.now(HKT)
    date_str = now.strftime('%Y年%m月%d日')
    weekday = ['一', '二', '三', '四', '五', '六', '日'][now.weekday()]

    lines = []
    # 時段標籤（07:00 / 12:00 / 18:00）
    hh = now.hour
    slot = "🌅 早報" if hh < 10 else ("☀️ 午報" if hh < 15 else ("🌆 晚報" if hh < 21 else "🌙 夜報"))
    lines.append(f"📰 *香港 + 美股新聞* · {slot} · 精華版")
    lines.append(f"📅 {date_str}（週{weekday}）{now.strftime('%H:%M')}")
    lines.append("")

    # 市場快照
    hsi = _hsi_quote()
    sp = _sp500_quote()
    if hsi:
        lines.append(f"🇭🇰 *恒指*：{hsi}")
    if sp:
        lines.append(f"🇺🇸 *標普500*：{sp}")
    w = _hko_weather()
    if w:
        lines.append(w)
    if hsi or sp or w:
        lines.append("")

    total = len(hk_articles) + len(us_articles)
    lines.append(f"📊 本次新增 {total} 條（香港 {len(hk_articles)} + 美股 {len(us_articles)}）· 只含未推送過新聞")
    lines.append("")

    # ---------- 香港新聞 ----------
    lines.append(f"🇭🇰 *【香港新聞】* {len(hk_articles)} 條")
    lines.append("━" * 23)
    lines.append("")
    if hk_articles:
        for i, art in enumerate(hk_articles, 1):
            score = art.get('score', 0)
            badge = " ⭐" if score >= 130 else (" ✨" if score >= 100 else "")
            lines.append(format_article(i, art, quality_badge=badge))
    else:
        lines.append("   （今日暫無符合條件的香港新聞）")
        lines.append("")

    # ---------- 美股新聞 ----------
    lines.append(f"🇺🇸 *【美股新聞】* {len(us_articles)} 條")
    lines.append("━" * 23)
    lines.append("")
    if us_articles:
        for i, art in enumerate(us_articles, 1):
            score = art.get('score', 0)
            badge = " ⭐" if score >= 130 else (" ✨" if score >= 100 else "")
            lines.append(format_article(i, art, quality_badge=badge))
    else:
        lines.append("   （今日暫無符合條件的美股新聞）")
        lines.append("")

    lines.append("━" * 23)
    # 候補（補足不足 10 條時顯示）
    for label, lst, want in (('🇭🇰 香港', stats.get('_more_hk'), 10),
                             ('🇺🇸 美股', stats.get('_more_us'), 10)):
        if not lst:
            continue
        lines.append(f"📌 *{label} 其他值得一提*")
        for i, t in enumerate(lst, 1):
            lines.append(f"  {i}. {t}")
        lines.append("")

    lines.append(f"📥 來源篩選：香港 {stats.get('hk_total', total)} 條 / 美股 {stats.get('us_total', total)} 條")
    lines.append(f"⏰ {now.strftime('%H:%M')} 香港時間 ｜ 🤖 新聞助手 · 精華版")
    return "\n".join(lines)


# ============================================================
# WhatsApp 推送（三個 provider，任選其一）
#   1) callmebot  — 最快：免費，個人 WhatsApp，需 API key（掃 QR 取得）
#   2) twilio     — 官方 BSP，需已核准 template（24h 窗外必須用模板）
#   3) meta       — Meta WhatsApp Cloud API，同樣需 template
# ============================================================

PUSH_NOTES = []          # 本次推送的診斷備註（寫入報告用）


def _md_to_whatsapp(text):
    """Markdown → WhatsApp 格式（*粗體* 通用；移除 Telegram 專用語法）"""
    t = text
    t = re.sub(r'`{1,3}', '', t)                  # 移除 code
    t = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', t)    # 移除圖片
    t = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', t)  # [文字](url) → 文字
    t = t.replace('━' * 23, '─────────────')
    t = re.sub(r'\n{3,}', '\n\n', t)
    return t.strip()


def _smart_chunks(text, max_len):
    """按行分段（避免切斷句子）"""
    if len(text) <= max_len:
        return [text]
    chunks, cur = [], ''
    for line in text.split('\n'):
        if len(cur) + len(line) + 1 > max_len and cur:
            chunks.append(cur.rstrip())
            cur = line + '\n'
        else:
            cur += line + '\n'
    if cur.strip():
        chunks.append(cur.rstrip())
    # 加上段號
    total = len(chunks)
    return [f"({i}/{total})\n{c}" if total > 1 else c for i, c in enumerate(chunks, 1)]


def send_whatsapp(config, message):
    """
    發送 WhatsApp 訊息（按 WHATSAPP_PROVIDER 分派）
    返回 True / False
    """
    provider = (config.get('WHATSAPP_PROVIDER', 'callmebot') or 'callmebot').strip().lower()
    text = _md_to_whatsapp(message)

    if provider == 'callmebot':
        phone = (config.get('WHATSAPP_PHONE', '') or '').strip()
        apikey = (config.get('CALLMEBOT_APIKEY', '') or '').strip()
        if not phone or not apikey or '你的' in phone:
            logger.error("❌ CallMeBot 未設定：請填 WHATSAPP_PHONE 與 CALLMEBOT_APIKEY")
            return False
        if not phone.startswith('+'):
            phone = '+' + phone.lstrip('+')
        ok_all = True
        # CallMeBot 單條限制較細，用 1400 字符分段
        for chunk in _smart_chunks(text, 1400):
            try:
                r = requests.get(
                    "https://api.callmebot.com/whatsapp.php",
                    params={'phone': phone, 'text': chunk, 'apikey': apikey},
                    headers={'User-Agent': 'Mozilla/5.0'},
                    timeout=25
                )
                body = (r.text or '')[:200]
                if r.status_code == 200 and 'error' not in body.lower():
                    logger.info("   ✅ WhatsApp (CallMeBot) 分段發送成功")
                else:
                    logger.error(f"   ❌ CallMeBot 失敗 {r.status_code}: {body}")
                    ok_all = False
                time.sleep(2)   # 避免觸發限流
            except Exception as e:
                logger.error(f"   ❌ CallMeBot 例外: {e}")
                ok_all = False
        return ok_all

    elif provider == 'greenapi':
        api_url = (config.get('GREENAPI_API_URL', 'https://api.greenapi.com') or '').strip().rstrip('/')
        id_inst = (config.get('GREENAPI_ID_INSTANCE', '') or '').strip()
        token = (config.get('GREENAPI_TOKEN', '') or '').strip()

        if not id_inst or not token or '你的' in id_inst or '你的' in token:
            logger.error("❌ Green API 未設定：請填 GREENAPI_ID_INSTANCE 與 GREENAPI_TOKEN")
            return False

        # 先確認 instance 已授權
        try:
            st_url = f"{api_url}/waInstance{id_inst}/getStateInstance/{token}"
            sr = requests.get(st_url, timeout=20)
            raw = (sr.text or '').strip()
            state = ''
            try:
                j = sr.json() or {}
                state = j.get('stateInstance') or j.get('state') or ''
            except Exception:
                state = raw.strip('"')
                if '<' in state or len(state) > 60:
                    if sr.status_code >= 400:
                        logger.error(f"❌ Green API 無法連線 (HTTP {sr.status_code})：請檢查 GREENAPI_ID_INSTANCE / GREENAPI_TOKEN / GREENAPI_API_URL")
                        return False
                    state = 'invalid'   # HTML 錯誤頁 → 視為認證失敗
            if sr.status_code == 401:
                logger.error("❌ Green API 認證失敗 (401)：請檢查 GREENAPI_ID_INSTANCE / GREENAPI_TOKEN")
                return False
            if state and state != 'authorized':
                logger.error(f"❌ Green API instance 未授權（state={state}）→ 請到 Console 掃 QR Code")
                return False
            if state == 'authorized':
                logger.info("   ✅ Green API instance 已授權")
        except Exception as e:
            logger.warning(f"   ⚠️  無法確認 instance 狀態（繼續嘗試發送）: {e}")

        # ---------- 決定收件對象：群組優先，其次個人號碼 ----------
        chat_id_wa = ''
        group_id = (config.get('WHATSAPP_CHAT_ID', '') or '').strip()
        if group_id:
            # 正規化：120363411776669772@G.US → 120363411776669772@g.us
            g = group_id.lower().replace(' ', '')
            if '@' not in g:
                g += '@g.us' if g.isdigit() and len(g) > 15 else '@c.us'
            chat_id_wa = g
            logger.info(f"   📤 目標：WhatsApp 群組 {chat_id_wa}")
        else:
            phone = (config.get('WHATSAPP_PHONE', '') or '').strip()
            if not phone:
                logger.error("❌ 缺 WHATSAPP_CHAT_ID（群組）或 WHATSAPP_PHONE（個人號碼）")
                return False
            digits = re.sub(r'\D', '', phone)
            chat_id_wa = f"{digits}@c.us"
            logger.info(f"   📤 目標：個人號碼 {chat_id_wa}")

        url = f"{api_url}/waInstance{id_inst}/sendMessage/{token}"
        ok_all = True
        # 預設「一條訊息出齊」，只有超過上限（Green API 20000 字）才分段
        try:
            max_chars = int((config.get('WHATSAPP_MAX_CHARS', '') or '20000').strip())
        except ValueError:
            max_chars = 20000
        single = (config.get('WHATSAPP_SINGLE_MESSAGE', 'true') or 'true').strip().lower() not in ('0', 'false', 'no')
        if single and len(text) <= max_chars:
            chunks = [text]
            logger.info(f"   📨 單一訊息發送（{len(text)} 字，上限 {max_chars}）")
        else:
            chunks = _smart_chunks(text, max_chars)
            logger.info(f"   📨 分段發送：{len(text)} 字 → {len(chunks)} 段（上限 {max_chars} 字/段）")
        for chunk in chunks:
            try:
                r = requests.post(url, json={'chatId': chat_id_wa, 'message': chunk},
                                  headers={'Content-Type': 'application/json'}, timeout=30)
                if r.status_code == 200:
                    mid = (r.json() or {}).get('idMessage', '')
                    logger.info(f"   ✅ Green API 發送成功（id={mid[:12]}…）")
                else:
                    logger.error(f"   ❌ Green API 失敗 {r.status_code}: {r.text[:200]}")
                    ok_all = False
                time.sleep(2)   # 避免觸發 WhatsApp 反濫用
            except Exception as e:
                logger.error(f"   ❌ Green API 例外: {e}")
                ok_all = False
        return ok_all

    elif provider == 'twilio':
        sid = (config.get('TWILIO_ACCOUNT_SID', '') or '').strip()
        token = (config.get('TWILIO_AUTH_TOKEN', '') or '').strip()
        frm = (config.get('TWILIO_WHATSAPP_FROM', '') or '').strip()   # whatsapp:+14155238886
        to = (config.get('TWILIO_WHATSAPP_TO', '') or '').strip()      # whatsapp:+852xxxx
        content_sid = (config.get('TWILIO_CONTENT_SID', '') or '').strip()
        if not all([sid, token, frm, to]) or '你的' in sid:
            logger.error("❌ Twilio 未設定（需 ACCOUNT_SID / AUTH_TOKEN / FROM / TO）")
            return False
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
        ok_all = True
        for chunk in _smart_chunks(text, 1500):
            data = {'From': frm, 'To': to}
            if content_sid:
                # 官方模板（24 小時窗外必須）：用 {{1}} 變數塞內容
                data.update({'ContentSid': content_sid,
                             'ContentVariables': json.dumps({'1': chunk})})
            else:
                data['Body'] = chunk
            try:
                r = requests.post(url, data=data, auth=(sid, token), timeout=25)
                if r.status_code in (200, 201):
                    logger.info("   ✅ WhatsApp (Twilio) 分段發送成功")
                else:
                    logger.error(f"   ❌ Twilio 失敗 {r.status_code}: {r.text[:200]}")
                    ok_all = False
                time.sleep(1)
            except Exception as e:
                logger.error(f"   ❌ Twilio 例外: {e}")
                ok_all = False
        return ok_all

    elif provider == 'meta':
        token = (config.get('META_WHATSAPP_TOKEN', '') or '').strip()
        phone_id = (config.get('META_PHONE_NUMBER_ID', '') or '').strip()
        to = (config.get('WHATSAPP_PHONE', '') or '').strip().lstrip('+')
        tpl = (config.get('META_TEMPLATE_NAME', '') or '').strip()
        if not all([token, phone_id, to, tpl]):
            logger.error("❌ Meta Cloud API 未設定（TOKEN / PHONE_NUMBER_ID / PHONE / TEMPLATE_NAME）")
            return False
        url = f"https://graph.facebook.com/v21.0/{phone_id}/messages"
        ok_all = True
        for chunk in _smart_chunks(text, 900):
            payload = {
                "messaging_product": "whatsapp",
                "to": to,
                "type": "template",
                "template": {
                    "name": tpl,
                    "language": {"code": config.get('META_TEMPLATE_LANG', 'zh_HK')},
                    "components": [{
                        "type": "body",
                        "parameters": [{"type": "text", "text": chunk}]
                    }]
                }
            }
            try:
                r = requests.post(url, json=payload,
                                  headers={'Authorization': f'Bearer {token}'}, timeout=25)
                if r.status_code in (200, 201):
                    logger.info("   ✅ WhatsApp (Meta) 分段發送成功")
                else:
                    logger.error(f"   ❌ Meta 失敗 {r.status_code}: {r.text[:200]}")
                    ok_all = False
                time.sleep(1)
            except Exception as e:
                logger.error(f"   ❌ Meta 例外: {e}")
                ok_all = False
        return ok_all

    else:
        logger.error(f"❌ 未知的 WHATSAPP_PROVIDER: {provider}（可用 callmebot / greenapi / twilio / meta）")
        return False


def push_all(config, message):
    """按 PUSH_CHANNEL 分派：telegram / whatsapp / both"""
    channel = (config.get('PUSH_CHANNEL', 'telegram') or 'telegram').strip().lower()
    results = {}
    notes = []

    # WhatsApp 憑證是否存在（用於診斷）
    prov = (config.get('WHATSAPP_PROVIDER', '') or '').strip().lower()
    wa_ready = False
    if prov == 'greenapi':
        wa_ready = bool((config.get('GREENAPI_ID_INSTANCE', '') or '').strip()
                        and (config.get('GREENAPI_TOKEN', '') or '').strip())
    elif prov == 'callmebot':
        wa_ready = bool((config.get('CALLMEBOT_APIKEY', '') or '').strip()
                        and (config.get('WHATSAPP_PHONE', '') or '').strip())
    elif prov in ('twilio', 'meta'):
        wa_ready = bool((config.get('TWILIO_ACCOUNT_SID', '') or config.get('META_WHATSAPP_TOKEN', '') or '').strip())

    if wa_ready and channel not in ('whatsapp', 'both'):
        notes.append(f"⚠️ WhatsApp 憑證已設定，但 PUSH_CHANNEL={channel} → 今次不會發 WhatsApp")
        logger.warning(notes[-1])
    if not wa_ready and channel in ('whatsapp', 'both'):
        notes.append(f"⚠️ WhatsApp 憑證不完整（provider={prov}）→ 無法發送")
        logger.warning(notes[-1])

    if channel in ('telegram', 'both'):
        token = (config.get('TELEGRAM_BOT_TOKEN', '') or '').strip()
        # 支援 TELEGRAM_CHAT_IDS（逗號分隔多個）或 TELEGRAM_CHAT_ID（單個）
        raw_ids = (config.get('TELEGRAM_CHAT_IDS', '') or config.get('TELEGRAM_CHAT_ID', '') or '').strip()
        ids = [x.strip() for x in raw_ids.replace(';', ',').split(',') if x.strip()]
        ok_all = False
        for cid in ids:
            one = send_telegram(token, cid, message) if token and cid else False
            logger.info(f"   Telegram → {cid}: {'✅' if one else '❌'}")
            ok_all = ok_all or one
        results['telegram'] = ok_all

    if channel in ('whatsapp', 'both'):
        if wa_ready:
            results['whatsapp'] = send_whatsapp(config, message)
        else:
            results['whatsapp'] = False
    else:
        results['whatsapp'] = 'skipped'

    logger.info(f"📤 推送結果：{results}")
    logger.info(f"📋 渠道={channel}｜provider={prov}｜whatsapp憑證={'有' if wa_ready else '無'}")
    PUSH_NOTES.clear()
    PUSH_NOTES.extend(notes)
    return results, any(v is True for v in results.values())


def send_telegram(token, chat_id, message):
    """發送 Telegram 消息（支持分段發送，超過 4096 字符自動拆分）"""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    
    # Telegram 消息長度限制 4096 字符
    MAX_LENGTH = 4000  # 留一點緩衝
    
    # 如果消息超過限制，分段發送
    if len(message) <= MAX_LENGTH:
        messages = [message]
    else:
        # 智能分段：按新聞條目分割
        messages = split_message_smart(message, MAX_LENGTH)
    
    success_count = 0
    for i, msg in enumerate(messages):
        if len(messages) > 1:
            # 多段消息，添加序號
            if i == 0:
                msg = msg  # 第一段不加前綴
            elif i == len(messages) - 1:
                msg = f"{msg}\n\n📄 (第 {i+1}/{len(messages)} 段)"
            else:
                msg = f"{msg}\n\n📄 (第 {i+1}/{len(messages)} 段，待續...)"
        
        payload = {
            'chat_id': chat_id,
            'text': msg,
            'parse_mode': 'Markdown',
            'disable_web_page_preview': False,
        }

        try:
            resp = requests.post(url, json=payload, timeout=30)
            result = resp.json()
            if result.get('ok'):
                success_count += 1
                if len(messages) > 1:
                    logger.info(f"✅ Telegram 推送成功！(第 {i+1}/{len(messages)} 段)")
                else:
                    logger.info("✅ Telegram 推送成功！")
            else:
                logger.error(f"❌ Telegram 推送失敗: {result.get('description', 'Unknown error')}")
                # 如果是 Markdown 解析錯誤，嘗試純文本發送
                if 'parse' in str(result.get('description', '')).lower():
                    payload['parse_mode'] = None
                    payload.pop('parse_mode', None)
                    resp = requests.post(url, json=payload, timeout=30)
                    result = resp.json()
                    if result.get('ok'):
                        success_count += 1
                        logger.info("✅ Telegram 推送成功（純文本模式）！")
                    else:
                        logger.error(f"❌ 重試失敗: {result.get('description')}")
                return False
            # 多段消息之間稍微延遲，避免限流
            if len(messages) > 1 and i < len(messages) - 1:
                time.sleep(1)
        except Exception as e:
            logger.error(f"❌ 發送異常: {e}")
            return False
    
    return success_count == len(messages)


def split_message_smart(message, max_length):
    """智能分割消息，盡量在新聞條目邊界分割"""
    if len(message) <= max_length:
        return [message]
    
    # 按段落分割（空行分隔）
    paragraphs = message.split('\n\n')
    messages = []
    current = []
    current_len = 0
    
    for para in paragraphs:
        para_len = len(para) + 2  # +2 for \n\n
        if current_len + para_len > max_length and current:
            # 當前段已滿，保存並開始新段
            messages.append('\n\n'.join(current))
            current = [para]
            current_len = para_len
        else:
            current.append(para)
            current_len += para_len
    
    if current:
        messages.append('\n\n'.join(current))
    
    # 如果某段仍然超長，硬截斷
    final_messages = []
    for msg in messages:
        if len(msg) > max_length:
            # 硬截斷，保留完整句子
            cut = msg[:max_length]
            last_period = max(cut.rfind('。'), cut.rfind('！'), cut.rfind('？'), cut.rfind('\n'))
            if last_period > max_length * 0.8:
                cut = cut[:last_period + 1]
            final_messages.append(cut + "\n\n...(待續)")
            # 剩餘部分繼續處理
            remaining = msg[len(cut):].strip()
            if remaining:
                final_messages.extend(split_message_smart(remaining, max_length))
        else:
            final_messages.append(msg)
    
    return final_messages


def diagnose():
    """診斷推送設定（python3 hk_us_daily_push.py --diagnose）"""
    cfg = load_config()
    print("=" * 56)
    print("🔍 推送設定診斷")
    print("=" * 56)

    channel = (cfg.get('PUSH_CHANNEL', 'telegram') or 'telegram').strip().lower()
    prov = (cfg.get('WHATSAPP_PROVIDER', 'callmebot') or '').strip().lower()
    print(f"PUSH_CHANNEL      : {channel}")
    print(f"WHATSAPP_PROVIDER : {prov}")
    print()

    status = []

    def chk(label, key, secret=False):
        v = (cfg.get(key, '') or '').strip()
        if not v:
            status.append(False)
            print(f"  ❌ {label:<22} 未設定")
        elif '你的' in v or v.startswith('your_'):
            status.append(False)
            print(f"  ❌ {label:<22} 仍是佔位字串（{v[:12]}…）")
        else:
            shown = (v[:6] + '****') if secret else v
            status.append(True)
            print(f"  ✅ {label:<22} {shown}")

    print("【Telegram】")
    chk('TELEGRAM_BOT_TOKEN', 'TELEGRAM_BOT_TOKEN', True)
    if (cfg.get('TELEGRAM_CHAT_IDS') or '').strip():
        chk('TELEGRAM_CHAT_IDS', 'TELEGRAM_CHAT_IDS')
    else:
        chk('TELEGRAM_CHAT_ID', 'TELEGRAM_CHAT_ID')

    print("\n【WhatsApp】")
    if prov == 'greenapi':
        chk('GREENAPI_ID_INSTANCE', 'GREENAPI_ID_INSTANCE')
        chk('GREENAPI_TOKEN', 'GREENAPI_TOKEN', True)
        chk('WHATSAPP_CHAT_ID', 'WHATSAPP_CHAT_ID')
    elif prov == 'callmebot':
        chk('WHATSAPP_PHONE', 'WHATSAPP_PHONE')
        chk('CALLMEBOT_APIKEY', 'CALLMEBOT_APIKEY', True)
    elif prov == 'twilio':
        chk('TWILIO_ACCOUNT_SID', 'TWILIO_ACCOUNT_SID')
        chk('TWILIO_AUTH_TOKEN', 'TWILIO_AUTH_TOKEN', True)
        chk('TWILIO_WHATSAPP_FROM', 'TWILIO_WHATSAPP_FROM')
        chk('TWILIO_WHATSAPP_TO', 'TWILIO_WHATSAPP_TO')
    elif prov == 'meta':
        chk('META_WHATSAPP_TOKEN', 'META_WHATSAPP_TOKEN', True)
        chk('META_PHONE_NUMBER_ID', 'META_PHONE_NUMBER_ID')
        chk('META_TEMPLATE_NAME', 'META_TEMPLATE_NAME')

    # Green API 連線測試
    if prov == 'greenapi' and all(status):
        print("\n【Green API 連線測試】")
        api_url = (cfg.get('GREENAPI_API_URL', 'https://api.greenapi.com') or '').strip().rstrip('/')
        id_inst = cfg.get('GREENAPI_ID_INSTANCE', '').strip()
        token = cfg.get('GREENAPI_TOKEN', '').strip()
        try:
            r = requests.get(f"{api_url}/waInstance{id_inst}/getStateInstance/{token}", timeout=20)
            print(f"  HTTP {r.status_code}")
            raw = (r.text or '').strip()
            try:
                j = r.json()
                print(f"  stateInstance: {j.get('stateInstance')}")
            except Exception:
                print(f"  raw: {raw[:160]}")
        except Exception as e:
            print(f"  ❌ 連線失敗: {e}")

    print()
    print("=" * 56)
    if channel == 'telegram':
        print("⚠️  PUSH_CHANNEL=telegram → 根本不會嘗試 WhatsApp！")
        print("   改為 PUSH_CHANNEL=both（或 whatsapp）才會發 WhatsApp。")
    elif not all(status):
        print("⚠️  WhatsApp 設定不完整，請補上上面標 ❌ 的項目。")
    else:
        print("✅ 設定看起來完整，可以測試：python3 hk_us_daily_push.py --test")
    print("=" * 56)
    return True


def send_test():
    """只發一條短測試訊息（不會抓新聞）"""
    cfg = load_config()
    now = datetime.now(HKT).strftime('%Y-%m-%d %H:%M')
    msg = ("🧪 *測試訊息*\n"
           f"🕐 {now}（香港時間）\n"
           "✅ 如果你見到這條訊息，推送設定成功。\n"
           "📰 正式推送會在每天 09:00 發送香港+美股新聞。")
    print("正在發送測試訊息…")
    results, ok = push_all(cfg, msg)
    print(f"\n結果：{results}")
    return ok


def main():
    """主函數"""
    logger.info("=" * 54)
    logger.info("🚀 香港 + 美股 每日新聞推送開始執行")
    logger.info("=" * 54)

    config = load_config()
    token = config.get('TELEGRAM_BOT_TOKEN', '').strip()
    chat_id = config.get('TELEGRAM_CHAT_ID', '').strip()

    report = {
        'run_at_hkt': datetime.now(HKT).isoformat(),
        'channel': (config.get('PUSH_CHANNEL', '') or 'MISSING').strip(),
        'wa_provider': (config.get('WHATSAPP_PROVIDER', '') or 'MISSING').strip(),
        'wa_credentials': {
            'GREENAPI_ID_INSTANCE': bool((config.get('GREENAPI_ID_INSTANCE', '') or '').strip()),
            'GREENAPI_TOKEN': bool((config.get('GREENAPI_TOKEN', '') or '').strip()),
            'WHATSAPP_CHAT_ID': (config.get('WHATSAPP_CHAT_ID', '') or '').strip() or None,
            'CALLMEBOT_APIKEY': bool((config.get('CALLMEBOT_APIKEY', '') or '').strip()),
        },
        'telegram_credentials': {
            'token': bool(token),
            'chat_ids': [x.strip() for x in ((config.get('TELEGRAM_CHAT_IDS') or config.get('TELEGRAM_CHAT_ID') or '')).replace(';', ',').split(',') if x.strip()],
        },
    }

    channel = (config.get('PUSH_CHANNEL', 'telegram') or 'telegram').strip().lower()
    if channel in ('telegram', 'both'):
        _ids = (config.get('TELEGRAM_CHAT_IDS', '') or config.get('TELEGRAM_CHAT_ID', '') or '')
        if not token or '你的' in token or not _ids.strip() or '你的' in _ids:
            logger.error("❌ Telegram 設定不完整（TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID）")
            if channel == 'telegram':
                print("\n⚠️  請在 config.env 填入 Telegram 設定，或設 PUSH_CHANNEL=whatsapp")
                return False
    if channel in ('whatsapp', 'both'):
        prov = (config.get('WHATSAPP_PROVIDER', 'callmebot') or '').strip().lower()
        need = {'callmebot': ['WHATSAPP_PHONE', 'CALLMEBOT_APIKEY'],
                'twilio': ['TWILIO_ACCOUNT_SID', 'TWILIO_AUTH_TOKEN', 'TWILIO_WHATSAPP_FROM', 'TWILIO_WHATSAPP_TO'],
                'meta': ['META_WHATSAPP_TOKEN', 'META_PHONE_NUMBER_ID', 'WHATSAPP_PHONE', 'META_TEMPLATE_NAME'],
                'greenapi': ['GREENAPI_ID_INSTANCE', 'GREENAPI_TOKEN']}.get(prov, [])
        missing = [k for k in need if not (config.get(k, '') or '').strip() or '你的' in (config.get(k, '') or '')]
        # Green API：群組 ID 或個人號碼二者其一
        if prov == 'greenapi' and not (config.get('WHATSAPP_CHAT_ID', '') or '').strip() \
                and not (config.get('WHATSAPP_PHONE', '') or '').strip():
            missing.append('WHATSAPP_CHAT_ID 或 WHATSAPP_PHONE')
        if missing:
            logger.error(f"❌ WhatsApp ({prov}) 設定不完整，缺少：{', '.join(missing)}")
            print(f"\n⚠️  請在 config.env 補上：{', '.join(missing)}")
            return False

    # 數量配置
    try:
        hk_count = int(config.get('NEWS_COUNT_HK', '10'))
    except ValueError:
        hk_count = 10
    try:
        us_count = int(config.get('NEWS_COUNT_US', '10'))
    except ValueError:
        us_count = 10

    global MAX_NEWS_AGE_HOURS
    max_age_hours = int(config.get('NEWS_MAX_AGE_HOURS', '72'))
    MAX_NEWS_AGE_HOURS = max_age_hours

    state = load_last_state()

    hk_articles, us_articles, stats = fetch_news(
        hk_count=hk_count, us_count=us_count, max_age_hours=max_age_hours,
        state=state, skip_pushed=True
    )

    # 沒有「新」新聞 → 不發送任何訊息（唔想重複轟炸）
    if not hk_articles and not us_articles:
        logger.info(f"⏭️  沒有未推送過的新聞（{max_age_hours} 小時內），本次不發送")
        print("⏭️  本次沒有新新聞，跳過推送（不會發空訊息）")
        report.update({'result': 'no_new_news', 'hk': 0, 'us': 0, 'push_results': None})
        write_run_report(report)
        logger.info("=" * 54)
        return True

    message = format_telegram_message(hk_articles, us_articles, stats)

    logger.info(f"準備推送（PUSH_CHANNEL={channel}）...")
    results, ok = push_all(config, message)
    report.update({
        'result': 'pushed' if ok else 'push_failed',
        'hk': len(hk_articles), 'us': len(us_articles),
        'push_results': {k: (v if isinstance(v, str) else bool(v)) for k, v in results.items()},
        'notes': list(PUSH_NOTES),
    })

    if ok:
        # 只有發送成功才記錄為「已推送」，失敗下次會重試
        record_pushed(state, hk_articles + us_articles)
        # 未入選的候選只作記錄，不寫入 history（下次仍可被選中）
        n_left = len(stats.get('_leftovers', []))
        if n_left:
            logger.info(f"📦 本次未入選 {n_left} 條（保留在候選池，下次仍可推送）")
        prune_state(state)
        save_state(state)
        logger.info(f"✅ 推送完成！已記錄 {len(hk_articles) + len(us_articles)} 條到歷史")
        print(f"\n✅ 已推送香港 {len(hk_articles)} 條 + 美股 {len(us_articles)} 條（全部為新新聞）")
        print(f"📱 推送渠道：{results}")
        print(f"📚 歷史記錄：{len(state['history'])} 條（保留 7 天）")
    else:
        logger.error("❌ 推送失敗（未記錄，下次會重試）")
    write_run_report(report)
    logger.info("=" * 54)
    return ok


if __name__ == '__main__':
    args = set(sys.argv[1:])
    if args & {'--diagnose', '-d'}:
        sys.exit(0 if diagnose() else 1)
    if args & {'--test', '-t'}:
        sys.exit(0 if send_test() else 1)
    success = main()
    sys.exit(0 if success else 1)

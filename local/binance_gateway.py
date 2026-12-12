"""Read-only Binance gateway. Fixed hosts/GET routes; credentials use Windows DPAPI."""
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib import request, error, parse

from storage import atomic_json

ROOT = Path(__file__).resolve().parent
STORE = ROOT / 'private' / 'binance.json'
LOCK = threading.RLock()
HOSTS = {
    ('demo', 'spot'): 'https://demo-api.binance.com',
    ('live', 'spot'): 'https://api.binance.com',
    ('demo', 'usdm'): 'https://demo-fapi.binance.com',
    ('live', 'usdm'): 'https://fapi.binance.com',
}
ERRORS = {
    -2015: '密钥、IP白名单或账户权限不匹配；也请核对密钥所属环境。',
    -2014: 'API Key格式不正确。', -1022: '签名失败，请检查HMAC Secret是否正确。',
    -1021: '请求时间超出允许范围，请检查电脑时间或网络延迟。',
    -1121: '该环境或市场没有这个交易对。',
    -4402: '该产品在账户所属地区不可用。',
    -1003: '请求过于频繁，请等待后再试。',
}


def profile(value):
    env, market = value.get('environment', 'demo'), value.get('market', 'usdm')
    if (env, market) not in HOSTS:
        raise ValueError('请选择模拟盘/实盘，以及现货/U本位合约')
    return env, market


def crypt(raw, decrypt=False):
    if os.name != 'nt':
        raise ValueError('密钥保存使用Windows账户加密，仅支持本机Windows')
    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = Blob()
    lib = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    fn = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ValueError('本机密钥加密或解密失败，请在原Windows账户中重新保存')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(ctypes.cast(output.data, ctypes.c_void_p))


def _load():
    if not STORE.exists():
        return {}
    try:
        return json.loads(STORE.read_text(encoding='utf-8'))
    except Exception:
        raise ValueError('币安连接配置无法读取，请检查本机配置文件') from None


def _settings(value):
    env, market = profile(value)
    item = _load().get(env + ':' + market, {})
    return env, market, item


def config(value):
    with LOCK:
        env, market, item = _settings(value)
        return {'environment': env, 'market': market, 'base_url': HOSTS[env, market],
                'configured': bool(item.get('credentials')), 'key_hint': item.get('key_hint', ''),
                'proxy': item.get('proxy', 'system'), 'read_only': True, 'key_type': 'HMAC',
                'key_origin':item.get('key_origin','unknown'),
                'demo_trading_ready':bool(env=='demo' and market=='usdm' and item.get('credentials') and item.get('key_origin')=='demo')}


def save(value):
    with LOCK:
        env, market = profile(value)
        mode = value.get('proxy', 'system')
        if mode not in ('system', 'clash', 'direct'):
            raise ValueError('无效代理方式')
        data = _load()
        item = dict(data.get(env + ':' + market, {}))
        key, secret = str(value.get('api_key', '')).strip(), str(value.get('api_secret', '')).strip()
        if key or secret:
            if not key or not secret:
                raise ValueError('更换密钥时，请同时填写API Key和Secret')
            if not re.fullmatch(r'[A-Za-z0-9_-]{8,512}', key) or len(secret) > 1024 or not secret.isascii() or any(c.isspace() for c in secret):
                raise ValueError('密钥格式不正确；此入口支持系统生成的HMAC密钥')
            origin = value.get('key_origin', 'unknown')
            if origin not in ('demo','live','unknown') or origin not in (env,'unknown'):
                raise ValueError('密钥创建环境与所选连接不匹配，请使用对应环境创建的密钥')
            item['credentials'] = crypt(json.dumps({'key': key, 'secret': secret}).encode()).hex()
            item['key_hint'] = '尾号 ' + key[-4:]
            item['key_origin'] = origin
            item['key_fingerprint'] = hashlib.sha256(key.encode()).hexdigest()[:24]
        item['proxy'] = mode
        data[env + ':' + market] = item
        atomic_json(STORE, data)
        return config(value)


def clear(value):
    with LOCK:
        env, market = profile(value)
        data = _load()
        data.pop(env + ':' + market, None)
        atomic_json(STORE, data)
        return config(value)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self, value):
        with LOCK:
            self.env, self.market, item = _settings(value)
            self.item = dict(item)
        self.base = HOSTS[self.env, self.market]
        self.prefix = '/api/v3' if self.market == 'spot' else '/fapi/v1'
        mode = self.item.get('proxy', 'system')
        proxies = None if mode == 'system' else ({} if mode == 'direct' else {
            'http': 'http://127.0.0.1:7897', 'https': 'http://127.0.0.1:7897'})
        self.opener = request.build_opener(request.ProxyHandler(proxies), NoRedirect())

    def get(self, path, params=None, signed=False):
        allowed = {self.prefix + x for x in ('/time', '/ticker/24hr', '/klines')}
        if self.market == 'usdm':
            allowed.update('/fapi/v1/' + x for x in ('markPriceKlines', 'fundingRate', 'exchangeInfo'))
        private = {'/api/v3/account'} if self.market == 'spot' else {'/fapi/v3/account', '/fapi/v3/positionRisk', '/fapi/v1/accountConfig'}
        if path not in (private if signed else allowed):
            raise ValueError('此连接仅支持已登记的只读接口')
        args, headers = dict(params or {}), {'User-Agent': 'Qlib-Local-Workbench/1.0'}
        if signed:
            if not self.item.get('credentials'):
                raise ValueError('当前环境尚未保存密钥，请先填写并保存')
            try:
                keys = json.loads(crypt(bytes.fromhex(self.item['credentials']), decrypt=True))
            except Exception:
                raise ValueError('本机密钥无法解密，请重新保存') from None
            server = self.get(self.prefix + '/time')
            args.update(timestamp=int(server['serverTime']), recvWindow=5000)
            query = parse.urlencode(args)
            args['signature'] = hmac.new(keys['secret'].encode(), query.encode(), hashlib.sha256).hexdigest()
            headers['X-MBX-APIKEY'] = keys['key']
        req = request.Request(self.base + path + ('?' + parse.urlencode(args) if args else ''), headers=headers, method='GET')
        try:
            with self.opener.open(req, timeout=15) as response:
                return json.loads(response.read(4_000_000))
        except error.HTTPError as exc:
            code = None
            try:
                payload = json.loads(exc.read(65536));code = payload.get('code')
            except Exception:
                pass
            detail = ERRORS.get(code, {403: '访问被安全规则拦截，请核对网络及账户状态。',
                451: '当前访问地区无法使用该服务。', 429: '请求过于频繁，请稍后再试。',
                418: '出口IP被临时限流封禁，请等待恢复。'}.get(exc.code, '币安拒绝请求，请核对市场、环境和账户权限。'))
            retry = exc.headers.get('Retry-After', '') if exc.headers else ''
            if retry.isdigit():
                detail += ' 建议等待 ' + retry + ' 秒。'
            # Never return upstream text, URLs, signatures, headers or credentials.
            raise ValueError(f'HTTP {exc.code}' + (f' / {code}' if isinstance(code, int) else '') + '：' + detail) from None
        except (error.URLError, TimeoutError, OSError):
            raise ValueError('连接失败或超时，请检查所选代理、网络和币安服务可用性') from None
        except (ValueError, KeyError):
            raise ValueError('币安返回了无法识别的数据，请稍后重试') from None

    def test(self):
        start = time.monotonic()
        server = self.get(self.prefix + '/time')
        public_ms = round((time.monotonic() - start) * 1000)
        authenticated = False
        if self.item.get('credentials'):
            self.get('/api/v3/account' if self.market == 'spot' else '/fapi/v3/account', signed=True)
            authenticated = True
        return {'ok': True, 'authenticated': authenticated, 'public_latency_ms': public_ms,
                'server_time': server['serverTime'], 'base_url': self.base,
                'message': '行情与账户连接成功' if authenticated else '行情连接成功；尚未验证账户密钥',
                'read_only': True}

    def account(self):
        raw = self.get('/api/v3/account' if self.market == 'spot' else '/fapi/v3/account', signed=True)
        if self.market == 'spot':
            balances = [{k: row.get(k, '0') for k in ('asset', 'free', 'locked')}
                        for row in raw.get('balances', []) if float(row.get('free', 0)) or float(row.get('locked', 0))]
            return {'market': 'spot', 'can_trade': raw.get('canTrade'), 'balances': balances,
                    'positions': [], 'summary': {}, 'read_only': True}
        positions = self.get('/fapi/v3/positionRisk', signed=True)
        permissions = self.get('/fapi/v1/accountConfig', signed=True)
        return {'market': 'usdm', 'can_trade': permissions.get('canTrade'),
                'summary': {k: raw.get(k) for k in ('totalWalletBalance', 'availableBalance', 'totalUnrealizedProfit', 'totalMarginBalance')},
                'balances': [{k: row.get(k) for k in ('asset', 'walletBalance', 'availableBalance', 'unrealizedProfit')}
                             for row in raw.get('assets', []) if float(row.get('walletBalance', 0)) or float(row.get('unrealizedProfit', 0))],
                'positions': [{k: row.get(k) for k in ('symbol', 'positionSide', 'positionAmt', 'entryPrice', 'markPrice', 'unRealizedProfit', 'liquidationPrice')}
                              for row in positions if float(row.get('positionAmt', 0))], 'read_only': True}

    def market_data(self, value):
        symbol = str(value.get('symbol', 'BTCUSDT')).upper().strip()
        if not re.fullmatch(r'[A-Z0-9_]{2,30}', symbol):
            raise ValueError('交易对格式不正确，例如BTCUSDT')
        interval = value.get('interval', '1h')
        if interval not in ('1m', '5m', '15m', '1h', '4h', '1d'):
            raise ValueError('不支持的K线周期')
        ticker = self.get(self.prefix + '/ticker/24hr', {'symbol': symbol})
        bars = self.get(self.prefix + '/klines', {'symbol': symbol, 'interval': interval, 'limit': 20})
        now = int(self.get(self.prefix + '/time')['serverTime'])
        return {'symbol': symbol, 'interval': interval, 'base_url': self.base,
                'ticker': {k: ticker.get(k) for k in ('lastPrice', 'priceChangePercent', 'highPrice', 'lowPrice', 'volume', 'quoteVolume')},
                'bars': [{'open_time': b[0], 'open': b[1], 'high': b[2], 'low': b[3], 'close': b[4],
                          'volume': b[5], 'close_time': b[6], 'closed': int(b[6]) < now} for b in bars]}


def dispatch(action, value):
    if not isinstance(value, dict):
        raise ValueError('需要JSON对象')
    if action == 'config':
        return config(value)
    if action == 'save':
        return save(value)
    if action == 'clear':
        return clear(value)
    client = Client(value)
    if action == 'test':
        return client.test()
    if action == 'account':
        return client.account()
    if action == 'market':
        return client.market_data(value)
    raise ValueError('未找到币安只读接口')

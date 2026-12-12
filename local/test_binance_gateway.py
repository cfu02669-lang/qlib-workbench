import hashlib
import hmac
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib import error, parse

import binance_gateway as b


class Response:
    def __init__(self, value): self.value = value
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, *args): return json.dumps(self.value).encode()


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Path(self.tmp.name) / 'private' / 'binance.json'
        self.patch = patch.object(b, 'STORE', self.store)
        self.patch.start(); self.addCleanup(self.patch.stop)
        self.value = {'environment': 'demo', 'market': 'usdm', 'proxy': 'direct'}
        self.key, self.secret = 'exampleKeyOnlyForUnitTests', 'exampleSecretOnlyForUnitTests'

    def saved(self):
        return b.save({**self.value, 'api_key': self.key, 'api_secret': self.secret})

    def test_dpapi_roundtrip_and_ciphertext(self):
        result = self.saved()
        raw = self.store.read_text()
        self.assertNotIn(self.key, raw); self.assertNotIn(self.secret, raw)
        self.assertNotIn(self.key, json.dumps(result)); self.assertNotIn(self.secret, json.dumps(result))
        item = json.loads(raw)['demo:usdm']
        decoded = json.loads(b.crypt(bytes.fromhex(item['credentials']), decrypt=True))
        self.assertEqual(decoded, {'key': self.key, 'secret': self.secret})

    def test_environment_market_isolation_and_blank_preserve(self):
        self.saved()
        b.save({**self.value, 'proxy': 'clash'})
        self.assertTrue(b.config(self.value)['configured'])
        self.assertFalse(b.config({**self.value, 'environment': 'live'})['configured'])
        self.assertFalse(b.config({**self.value, 'market': 'spot'})['configured'])
        b.clear({**self.value, 'environment': 'live'})
        self.assertTrue(b.config(self.value)['configured'])
        b.clear(self.value)
        self.assertFalse(b.config(self.value)['configured'])

    def test_invalid_input_does_not_write(self):
        for value in [dict(self.value, environment='custom'), dict(self.value, proxy='http://other'),
                      dict(self.value, api_key=self.key), dict(self.value, api_secret=self.secret),
                      dict(self.value, api_key=self.key, api_secret='line\nbreak')]:
            with self.assertRaises(ValueError): b.save(value)
        self.assertFalse(self.store.exists())

    def test_signing_time_and_host_are_bound_to_profile(self):
        self.saved(); c = b.Client(self.value); calls = []
        def send(req, timeout):
            calls.append(req)
            return Response({'serverTime': 1234567} if req.full_url.endswith('/time') else {'canTrade': True})
        with patch.object(c.opener, 'open', side_effect=send):
            self.assertTrue(c.get('/fapi/v3/account', signed=True)['canTrade'])
        self.assertEqual(len(calls), 2)
        req = calls[1]; self.assertTrue(req.full_url.startswith('https://demo-fapi.binance.com/'))
        query = parse.urlsplit(req.full_url).query
        text, signature = query.rsplit('&signature=', 1)
        self.assertEqual(signature, hmac.new(self.secret.encode(), text.encode(), hashlib.sha256).hexdigest())
        self.assertIn('timestamp=1234567', text)
        self.assertEqual(req.get_method(), 'GET')

    def test_no_private_request_without_key_and_no_order_routes(self):
        c = b.Client(self.value)
        with patch.object(c.opener, 'open') as opened:
            with self.assertRaises(ValueError): c.get('/fapi/v3/account', signed=True)
            for path in ['/fapi/v1/order', '/api/v3/order', 'https://other.invalid', '/sapi/v1/capital/withdraw/apply']:
                with self.assertRaises(ValueError): c.get(path, signed=True)
            opened.assert_not_called()

    def test_error_redaction_and_no_automatic_rate_limit_retry(self):
        c = b.Client(self.value)
        secret_text = self.key + self.secret
        for status, code in [(401, -2015), (400, -1022), (403, None), (451, None), (429, -1003), (418, None), (302, None)]:
            exc = error.HTTPError('https://host/?signature=' + secret_text, status, secret_text,
                                  {'Retry-After': '30'}, io.BytesIO(json.dumps({'code': code, 'msg': secret_text}).encode()))
            with patch.object(c.opener, 'open', side_effect=exc) as opened:
                with self.assertRaises(ValueError) as caught: c.get('/fapi/v1/time')
                self.assertNotIn(secret_text, str(caught.exception)); self.assertNotIn('signature=', str(caught.exception))
                self.assertEqual(opened.call_count, 1)

    def test_redirect_is_not_followed(self):
        self.assertIsNone(b.NoRedirect().redirect_request(None, None, None, None, None, None))

    def test_public_test_does_not_claim_account_authentication(self):
        c = b.Client(self.value)
        with patch.object(c, 'get', return_value={'serverTime': 1000}) as get:
            result = c.test()
        self.assertFalse(result['authenticated']); self.assertTrue(result['read_only'])
        self.assertEqual(get.call_count, 1)

    def test_market_marks_forming_bar_and_validates_before_network(self):
        c = b.Client(self.value)
        with patch.object(c, 'get', side_effect=[{'lastPrice': '1'},
             [[0, '1', '2', '1', '2', '5', 999], [1000, '2', '3', '1', '2', '8', 1999]], {'serverTime': 1500}]):
            out = c.market_data({'symbol': 'btcusdt'})
        self.assertEqual([r['closed'] for r in out['bars']], [True, False])
        with patch.object(c, 'get') as get:
            with self.assertRaises(ValueError): c.market_data({'symbol': '../account'})
            with self.assertRaises(ValueError): c.market_data({'interval': 'bad'})
            get.assert_not_called()

    def test_spot_and_futures_account_projection(self):
        spot = b.Client({**self.value, 'market': 'spot'})
        with patch.object(spot, 'get', return_value={'canTrade': True, 'secretField': self.secret,
             'balances': [{'asset': 'BTC', 'free': '1', 'locked': '0'}, {'asset': 'ETH', 'free': '0', 'locked': '0'}]}):
            result = spot.account()
        self.assertEqual(len(result['balances']), 1); self.assertNotIn(self.secret, json.dumps(result))
        future = b.Client(self.value)
        with patch.object(future, 'get', side_effect=[{'totalWalletBalance': '10', 'assets': []},
            [{'symbol': 'BTCUSDT', 'positionAmt': '-0.1'}, {'symbol': 'ETHUSDT', 'positionAmt': '0'}], {'canTrade': True}]):
            result = future.account()
        self.assertEqual(len(result['positions']), 1); self.assertEqual(result['summary']['totalWalletBalance'], '10')
        self.assertIs(result['can_trade'], True)

    def test_account_config_is_signed_read_only(self):
        self.saved(); c = b.Client(self.value)
        with patch.object(c.opener, 'open', side_effect=[Response({'serverTime': 123}), Response({'canTrade': True})]) as opened:
            self.assertIs(c.get('/fapi/v1/accountConfig', signed=True)['canTrade'], True)
        req = opened.call_args.args[0]
        self.assertEqual(req.get_method(), 'GET')
        self.assertTrue(req.full_url.startswith('https://demo-fapi.binance.com/fapi/v1/accountConfig?'))
        self.assertIn('signature=', req.full_url)
        with patch.object(c.opener, 'open') as opened:
            with self.assertRaises(ValueError): c.get('/fapi/v1/accountConfig')
            opened.assert_not_called()


class GatewayHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        import threading
        from web.server import Handler
        from urllib import request
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = 'http://127.0.0.1:' + str(cls.server.server_port)
        cls.opener = request.build_opener(request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()

    def post(self, action, value, origin=None):
        from urllib import request
        req = request.Request(self.url + '/api/binance/' + action, data=json.dumps(value).encode(),
                              headers={'Content-Type': 'application/json', 'Origin': origin or self.url})
        return self.opener.open(req, timeout=5)

    def test_http_profile_and_cross_site_rejection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(b, 'STORE', Path(tmp) / 'keys.json'):
            with self.post('save', {'api_key': 'unitKeyForHTTP', 'api_secret': 'unitSecretForHTTP'}) as response:
                text = response.read().decode()
            self.assertTrue(json.loads(text)['configured'])
            self.assertNotIn('unitSecretForHTTP', text); self.assertNotIn('unitKeyForHTTP', text)
            with self.post('config', {'environment': 'live'}) as response:
                self.assertFalse(json.load(response)['configured'])
            with self.assertRaises(error.HTTPError) as caught:
                self.post('config', {}, 'https://untrusted.invalid')
            self.assertEqual(caught.exception.code, 400)

    def test_static_frontend_and_no_get_credentials(self):
        with self.opener.open(self.url + '/binance.js', timeout=5) as response:
            self.assertIn(b'pages.binance', response.read())
        with self.assertRaises(error.HTTPError) as caught:
            self.opener.open(self.url + '/api/binance/config', timeout=5)
        self.assertEqual(caught.exception.code, 404)

    def test_strategy_templates_and_new_jobs_require_editor_code(self):
        with self.post('strategy-templates',{}) as response:
            templates=json.load(response)['templates']
        self.assertEqual([t['id'] for t in templates],['ai_grid','ma_cross'])
        self.assertTrue(all('def on_bar(' in t['code'] for t in templates))
        with self.opener.open(self.url+'/binance_strategy.js',timeout=5) as response:
            self.assertIn(b'bnCodePanel',response.read())
        from urllib import request
        req=request.Request(self.url+'/api/job',data=json.dumps({'kind':'binance_backtest','params':{}}).encode(),
                            headers={'Content-Type':'application/json','Origin':self.url})
        with self.assertRaises(error.HTTPError) as caught:self.opener.open(req,timeout=5)
        self.assertIn('自由代码编辑器',json.load(caught.exception)['error'])

    def test_online_start_requires_explicit_demo_key_origin_before_job_creation(self):
        from web import server
        from urllib import request
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp);jobs=folder/'jobs';jobs.mkdir()
            with patch.object(b,'STORE',folder/'keys.json'),patch.object(server,'JOBS',jobs):
                b.save({'api_key':'unitFormalKey','api_secret':'unitSecret','environment':'demo','market':'usdm'})
                req=request.Request(self.url+'/api/job',data=json.dumps({'kind':'binance_online','params':{}}).encode(),
                                    headers={'Content-Type':'application/json','Origin':self.url})
                with self.assertRaises(error.HTTPError) as caught:self.opener.open(req,timeout=5)
                body=json.load(caught.exception)
                self.assertIn('专用密钥',body['error'])
                self.assertEqual(list(jobs.glob('*/job.json')),[])


if __name__ == '__main__': unittest.main()

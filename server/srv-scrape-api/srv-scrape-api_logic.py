import urllib.request
import urllib.parse
import urllib.error
import html.parser
import re
import time
import threading
import os

# >>> declare_contract
def declare_contract(ctx):
    ctx.inputs({'query': 'string?', 'token': 'string?', 'url': 'string'})
    ctx.outputs({'cached': 'boolean', 'results': 'list', 'status': 'string'})
    ctx.uses('urllib.request')
    ctx.uses('urllib.parse')
    ctx.uses('urllib.error')
    ctx.uses('html.parser')
    ctx.uses('re')
    ctx.uses('time')
    ctx.uses('threading')
    ctx.uses('os')
# <<< declare_contract

# >>> handle
import urllib.request
import urllib.parse
import urllib.error
import html.parser
import re
import time
import threading
import os

_cache = {}
_cache_lock = threading.Lock()
_rate_limiters = {}
_rate_lock = threading.Lock()

MAX_BODY_SIZE = 1_000_000
REQUEST_TIMEOUT = 10

class LinkParser(html.parser.HTMLParser):
    def __init__(self, base_url):
        super().__init__()
        self.base_url = base_url
        self.links = []
        self.text = []
        self._in_script = False
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            if tag == 'script':
                self._in_script = True
            else:
                self._in_style = True
        if tag == 'a':
            for attr, value in attrs:
                if attr == 'href' and value:
                    absolute = urllib.parse.urljoin(self.base_url, value)
                    self.links.append(absolute)

    def handle_endtag(self, tag):
        if tag == 'script':
            self._in_script = False
        if tag == 'style':
            self._in_style = False

    def handle_data(self, data):
        if self._in_script or self._in_style:
            return
        stripped = data.strip()
        if stripped:
            self.text.append(stripped)

class RateLimiter:
    def __init__(self, rate=1.0, capacity=5):
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def allow(self):
        with self.lock:
            now = time.monotonic()
            elapsed = now - self.last
            self.last = now
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False

def get_rate_limiter(token):
    with _rate_lock:
        if token not in _rate_limiters:
            _rate_limiters[token] = RateLimiter(rate=1.0, capacity=5)
        return _rate_limiters[token]

def fetch_url(url):
    req = urllib.request.Request(
        url,
        headers={'User-Agent': 'Mozilla/5.0 (compatible; srv-scrape-api/1.0)'}
    )
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
            status = resp.getcode()
            raw = resp.read(MAX_BODY_SIZE + 1)
            if len(raw) > MAX_BODY_SIZE:
                return status, None, 'response_too_large'
            content_type = resp.headers.get('Content-Type', '')
            charset = 'utf-8'
            m = re.search(r'charset=([\w-]+)', content_type, re.IGNORECASE)
            if m:
                charset = m.group(1)
            try:
                body = raw.decode(charset, errors='replace')
            except Exception:
                body = raw.decode('utf-8', errors='replace')
            return status, body, None
    except urllib.error.HTTPError as e:
        return e.code, None, f'http_error_{e.code}'
    except urllib.error.URLError as e:
        return None, None, f'url_error: {e}'
    except Exception as e:
        return None, None, f'unexpected_error: {e}'

def is_google_blocked(body):
    if not body:
        return False
    lower = body.lower()
    indicators = ['captcha', 'unusual traffic', 'automated queries', 'robot', 'verify you are human']
    return any(ind in lower for ind in indicators)

def handle(inputs):
    token = inputs.get('token')
    query = inputs.get('query')
    url = inputs.get('url')

    expected_token = os.environ.get('SCRAPE_API_TOKEN')
    if not expected_token or token != expected_token:
        return {'_response': {'status': 401, 'body_bytes': b'{\"error\": \"unauthorized\"}', 'content_type': 'application/json'}}

    if not url:
        return {'_response': {'status': 400, 'body_bytes': b'{\"error\": \"url is required\"}', 'content_type': 'application/json'}}

    if query is not None and query.strip() == '':
        return {'_response': {'status': 400, 'body_bytes': b'{\"error\": \"query must not be empty\"}', 'content_type': 'application/json'}}

    limiter = get_rate_limiter(token)
    if not limiter.allow():
        return {'_response': {'status': 429, 'body_bytes': b'{\"error\": \"rate limit exceeded\"}', 'content_type': 'application/json'}}

    cache_key = f"{url}|{query or ''}"
    with _cache_lock:
        if cache_key in _cache:
            entry = _cache[cache_key]
            return {'cached': True, 'results': entry['results'], 'status': entry['status']}

    status, body, error = fetch_url(url)

    if error == 'response_too_large':
        return {'_response': {'status': 502, 'body_bytes': b'{\"error\": \"response too large\"}', 'content_type': 'application/json'}}

    if status is None:
        return {'_response': {'status': 502, 'body_bytes': b'{\"error\": \"target unreachable\"}', 'content_type': 'application/json'}}

    if status != 200:
        return {'cached': False, 'results': [], 'status': f'http_{status}'}

    if is_google_blocked(body):
        return {'cached': False, 'results': [], 'status': 'google_blocked'}

    results = []
    if body:
        try:
            parser = LinkParser(url)
            parser.feed(body)
            results = parser.links[:50]
        except Exception:
            results = []

    entry = {'results': results, 'status': 'ok'}
    with _cache_lock:
        _cache[cache_key] = entry

    return {'cached': False, 'results': results, 'status': 'ok'}
# <<< handle

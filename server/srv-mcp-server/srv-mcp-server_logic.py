import os
import time
import json
import threading

# >>> declare_contract
def declare_contract(ctx):
    ctx.inputs({'target': 'string', 'query': 'string', 'token': 'string?', 'rate_limit_key': 'string?'})
    ctx.outputs({'result': 'string', 'status': 'string', 'error': 'string?'})
    ctx.uses('os')
    ctx.uses('time')
    ctx.uses('json')
    ctx.uses('threading')
    ctx.data('rate_limit_state')
    ctx.data('route_config')
# <<< declare_contract

# >>> handle
def handle(inputs):
    import os
    import time
    import json
    import threading

    # Read injected data assets (rate limit state and route config)
    assets = inputs.get('_assets', {})
    rate_limit_state = assets.get('rate_limit_state')
    if rate_limit_state is None:
        rate_limit_state = {'buckets': {}, 'lock': threading.Lock()}
        assets['rate_limit_state'] = rate_limit_state

    route_config = assets.get('route_config')
    if route_config is None:
        route_config = {'route_id': 'mcp-internal-scrape', 'target_component': 'srv-scrape-api'}
        assets['route_config'] = route_config

    ALLOWED_TARGETS = {'google_search', 'non_login_protected_sites'}
    MODERATE_LIMIT = 10  # requests per minute per client
    WINDOW_SECONDS = 60

    target = inputs.get('target', '')
    query = inputs.get('query', '')
    token = inputs.get('token')
    rate_limit_key = inputs.get('rate_limit_key') or 'default'

    # Validate required fields
    if not target or not query:
        return {'result': '', 'status': 'error', 'error': 'Missing required fields: target and query'}

    # Validate target
    if target not in ALLOWED_TARGETS:
        return {'result': '', 'status': 'error', 'error': f'Unsupported target: {target}. Allowed: google_search, non_login_protected_sites'}

    # Token authentication via environment variable
    expected_token = os.environ.get('MCP_AUTH_TOKEN')
    if expected_token is None:
        return {'result': '', 'status': 'error', 'error': 'Server authentication not configured'}
    if token != expected_token:
        return {'result': '', 'status': 'error', 'error': 'Missing or invalid auth token'}

    # Moderate rate limiting per client/session (in-memory, ephemeral)
    now = time.time()
    with rate_limit_state['lock']:
        bucket = rate_limit_state['buckets'].get(rate_limit_key, {'count': 0, 'window_start': now})
        if now - bucket['window_start'] > WINDOW_SECONDS:
            bucket = {'count': 0, 'window_start': now}
        if bucket['count'] >= MODERATE_LIMIT:
            return {'result': '', 'status': 'error', 'error': 'Rate limit exceeded (moderate threshold). Try again later.'}
        bucket['count'] += 1
        rate_limit_state['buckets'][rate_limit_key] = bucket

    # Prepare scrape request for forwarding to srv-scrape-api via route_id 'mcp-internal-scrape'
    scrape_request = {
        'route_id': route_config.get('route_id', 'mcp-internal-scrape'),
        'target': target,
        'query': query,
        'usage': 'personal_use_only'
    }

    try:
        request_json = json.dumps(scrape_request)
    except (TypeError, ValueError) as e:
        return {'result': '', 'status': 'error', 'error': f'Malformed scrape request: {str(e)}'}

    # Return text-based JSON response indicating the scrape request was prepared
    response = {
        'result': request_json,
        'status': 'ok',
        'error': None
    }

    try:
        json.dumps(response)
    except (TypeError, ValueError) as e:
        return {'result': '', 'status': 'error', 'error': f'Non-JSON-serializable result: {str(e)}'}

    return response
# <<< handle

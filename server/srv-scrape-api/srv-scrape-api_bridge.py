# >>> declare_bridge
def declare_bridge(ctx):
    ctx.route('/api/scrape', 'POST', 'mcp-scrape-access')
    ctx.feeds('srv-scrape-api')
    ctx.validate({'rule': 'token_auth', 'description': 'Token auth via env var'})
    ctx.validate({'rule': 'rate_limit', 'description': 'Token bucket rate limiting'})
    ctx.validate({'rule': 'url_required', 'description': 'URL is required input'})
# <<< declare_bridge

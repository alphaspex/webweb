# >>> declare_bridge
def declare_bridge(ctx):
    ctx.route('/api/mcp/scrape', 'POST', 'mcp-internal-scrape')
    ctx.feeds('srv-scrape-api')
# <<< declare_bridge

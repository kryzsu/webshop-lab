"""A tiny browser page (/ui) for the lab, so that every API call can be made without curl.

The same file is used by all three services; each service adds its own part (``extra``).
The buttons call the REST API of the service with fetch() and show the answer and the replica (pod) that answered.
"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__SERVICE__</title>
<style>
  body { font-family: system-ui, sans-serif; max-width: 860px; margin: 1.5em auto; padding: 0 16px; color: #222; }
  h1 { margin-bottom: .2em; }
  section { border: 1px solid #ddd; border-radius: 8px; padding: .4em 1em 1em; margin: 1em 0; }
  button { margin: 3px 4px 3px 0; padding: .35em .8em; cursor: pointer; }
  input { width: 7em; margin-right: .5em; }
  pre { background: #f4f4f4; padding: .6em; border-radius: 6px; white-space: pre-wrap; word-break: break-all; min-height: 3em; }
  .pod { font-family: monospace; background: #eef; padding: 0 .3em; }
</style>
</head>
<body>
<h1>__SERVICE__</h1>
<p>This page was served by pod <span class="pod">__POD__</span>.
   Every button below is a new request, which may be answered by another replica.</p>

<section>
  <h2>Health</h2>
  <button onclick="call('GET', '/health/live')">GET /health/live</button>
  <button onclick="call('GET', '/health/ready')">GET /health/ready</button><br>
  <button onclick="call('POST', '/admin/live/off')">liveness OFF</button>
  <button onclick="call('POST', '/admin/live/on')">liveness ON</button>
  <button onclick="call('POST', '/admin/ready/off')">readiness OFF</button>
  <button onclick="call('POST', '/admin/ready/on')">readiness ON</button>
  <button onclick="who()">who answers? (10 requests)</button>
</section>

__EXTRA__

<h2>Answer</h2>
<pre id="out">(press a button)</pre>

<script>
  const out = document.getElementById('out');
  async function call(method, url, body) {
    try {
      const r = await fetch(url, {
        method,
        headers: body ? { 'Content-Type': 'application/json' } : {},
        body: body ? JSON.stringify(body) : undefined,
        cache: 'no-store'
      });
      let text = await r.text();
      try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { /* not JSON */ }
      out.textContent = method + ' ' + url + '  ->  HTTP ' + r.status +
                        '   (pod ' + (r.headers.get('X-Served-By') || '?') + ')\\n\\n' + text;
    } catch (e) {
      out.textContent = method + ' ' + url + '  ->  ' + e;
    }
  }
  async function who() {
    const pods = {};
    for (let i = 0; i < 10; i++) {
      const r = await fetch('/', { cache: 'no-store' });
      const pod = r.headers.get('X-Served-By') || ('HTTP ' + r.status);
      pods[pod] = (pods[pod] || 0) + 1;
    }
    out.textContent = '10 x GET /  ->  answers per pod\\n\\n' + JSON.stringify(pods, null, 2);
  }
  const val = id => document.getElementById(id).value;
</script>
</body>
</html>
"""


def page(service, pod, extra=""):
    return PAGE.replace("__SERVICE__", service).replace("__POD__", pod).replace("__EXTRA__", extra)

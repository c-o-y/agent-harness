"""Send a narrowly scoped request to the Grok Bot helper routine."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


def send_to_grok(task):
    endpoint = os.environ.get("GROKBOT_WEBHOOK_URL")
    key = os.environ.get("GROKBOT_WEBHOOK_KEY")
    if not endpoint or not key:
        raise ValueError("Set GROKBOT_WEBHOOK_URL and GROKBOT_WEBHOOK_KEY for your routine.")
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Use the HTTPS webhook URL shown in your Grok Bot routine.")
    body = json.dumps({"task": task, "role": "advisory helper"}).encode("utf-8")
    request = urllib.request.Request(
        endpoint, data=body, method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as reply:
            if reply.status != 200:
                raise ValueError("Grok Bot returned HTTP {}.".format(reply.status))
    except urllib.error.HTTPError as error:
        raise ValueError("Grok Bot returned HTTP {}.".format(error.code))
    except urllib.error.URLError:
        raise ValueError("Grok Bot could not be reached.")
    print("Grok Bot accepted the request. Check the routine chat for its reply.")

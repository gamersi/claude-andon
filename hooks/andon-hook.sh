#!/bin/sh
# Claude Code hook -> andon daemon. Forwards the hook JSON from stdin.
# Must never slow down or break Claude: 1s cap, no stdout, always exit 0.
curl -s -o /dev/null -m 1 --connect-timeout 0.3 --noproxy '*' -H 'Expect:' -X POST -H 'Content-Type: application/json' -H "X-Andon-Pid: $$" \
  --data-binary @- "${CLAUDE_ANDON_URL:-http://127.0.0.1:7771}/hook" >/dev/null 2>&1
exit 0

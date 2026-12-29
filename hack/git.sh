#!/usr/bin/env bash
for s in $(ls -t /tmp/ssh-*/agent.* 2>/dev/null); do
  if SSH_AUTH_SOCK=$s timeout 3 ssh-add -l >/dev/null 2>&1; then
    export SSH_AUTH_SOCK=$s
    break
  fi
done
exec git "$@"

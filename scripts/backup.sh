#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "$0")/common.sh"
[[ $# == 2 ]] || die "Usage: sudo $0 production|test /root/backups"
init "$1"
managed
private_dest "$2"
active=0
if systemctl is-active --quiet "$s.service"; then active=1; fi
trap 'if [[ $active == 1 ]]; then systemctl start "$s.service"; fi' EXIT
systemctl stop "$s.service"
snapshot

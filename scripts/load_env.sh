#!/usr/bin/env bash
# Field Cache
# Copyright (c) 2026 Field Cache contributors.
# Based on PrepperCache, Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Shell helpers for loading the installer configuration.

load_fieldcache_env() {
  local env_file="${1:?missing env file path}"
  # shellcheck disable=SC1090
  source "$env_file"
  export FIELDCACHE_ENV_FILE="${FIELDCACHE_ENV_FILE:-$env_file}"
}

validate_ap_passphrase() {
  local passphrase="${1-}"
  [[ ${#passphrase} -ge 12 && ${#passphrase} -le 63 && "${passphrase,,}" != "prepperlocal" ]]
}

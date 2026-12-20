# Run from the SeaweedFS start script after bucket creation. Filer rules live on the
# PVC. Remember which ones we set so disabling expiry leaves manual rules alone.
state=/data/.posthog-replay-expiry
if [ -n "$replay_bucket" ] || [ -d "$state" ]; then
  mkdir -p "$state"

  # weed shell can exit 0 on errors. Read back the TTL of the exact location in
  # fs.configure's formatted JSON. An unreadable configuration is not an empty one.
  read_ttl() {
    echo fs.configure | weed_shell | awk -F '"' -v prefix="$1" '
      $2 == "locations" { valid=1 }
      $2 == "locationPrefix" { selected=($4 == prefix) }
      selected && $2 == "ttl" { ttl=$4 }
      END { if (!valid) exit 1; print ttl }'
  }

  set_ttl() {
    echo "fs.configure -locationPrefix=$1 -ttl=$2 -apply" | weed_shell >/dev/null
    actual=$(read_ttl "$1")
    if [ "$actual" != "$2" ]; then
      echo "could not set the TTL of $1 to $2" >&2
      exit 1
    fi
  }

  # PostHog's 6m is six months. SeaweedFS uses M for months and m for minutes.
  for rule in 30d:30d 90d:90d 6m:6M 1y:1y 5y:5y; do
    period=${rule%%:*}
    ttl=${rule#*:}
    marker="$state/$period"
    if [ -f "$marker" ]; then
      previous=$(cat "$marker")
      if [ "$previous" != "$replay_bucket" ]; then
        case "$previous" in ''|*[!a-zA-Z0-9._-]*) echo "invalid bucket in $marker" >&2; exit 1 ;; esac
        old="/buckets/$previous/session_recordings/$period/"
        current=$(read_ttl "$old")
        # Zero disables expiry for future writes without deleting other settings on the prefix.
        if [ "$current" = "$ttl" ]; then set_ttl "$old" 0m; fi
        rm -f "$marker"
      fi
    fi
    if [ -z "$replay_bucket" ]; then continue; fi
    prefix="/buckets/$replay_bucket/session_recordings/$period/"
    current=$(read_ttl "$prefix")
    case "$current" in
      "$ttl") continue ;;
      ''|0m)
        printf '%s\n' "$replay_bucket" > "$marker.tmp"
        mv "$marker.tmp" "$marker"
        set_ttl "$prefix" "$ttl" ;;
      *) echo "existing TTL $current conflicts with $ttl for $prefix" >&2; exit 1 ;;
    esac
  done
fi

#!/usr/bin/env bash
set -Eeuo pipefail

branch="${1:?branch is required}"
commit="${2:?commit is required}"
repo_dir="${SENTINEL_WEB_REPO_DIR:-/home/mainsup/projects/sentinel-web}"
node_bin_dir="${SENTINEL_NODE_BIN_DIR:-/home/mainsup/.nvm/versions/node/v24.18.1/bin}"

# Prevent simultaneous or duplicate webhook deliveries from building at once.
exec 9>/tmp/dse-sentinel-web-deploy.lock
flock -n 9 || {
  echo "A Sentinel Web deployment is already running"
  exit 0
}

if [[ ! "$branch" =~ ^[A-Za-z0-9._/-]+$ || "$branch" == -* || "$branch" == *..* ]]; then
  echo "Invalid deployment branch" >&2
  exit 2
fi
if [[ ! "$commit" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "Invalid deployment commit" >&2
  exit 2
fi

origin="$(git -C "$repo_dir" remote get-url origin)"
case "${origin%/}" in
  https://github.com/MAINSUP/sentinel-web|https://github.com/MAINSUP/sentinel-web.git|git@github.com:MAINSUP/sentinel-web|git@github.com:MAINSUP/sentinel-web.git)
    ;;
  *)
    echo "Unexpected Sentinel Web origin: $origin" >&2
    exit 3
    ;;
esac

echo "Fetching $branch for requested commit $commit"
git -C "$repo_dir" fetch --quiet origin "$branch"
target="$(git -C "$repo_dir" rev-parse FETCH_HEAD)"
git -C "$repo_dir" merge-base --is-ancestor "$commit" "$target" || {
  echo "Requested commit is not on the fetched deployment branch" >&2
  exit 4
}

# Fast-forward only: local server edits or divergent history stop deployment.
git -C "$repo_dir" merge --ff-only "$target"
export PATH="$node_bin_dir:$PATH"
npm ci --prefix "$repo_dir"
npm run build --prefix "$repo_dir"
sudo -n /usr/bin/systemctl restart sentinel-web.service
sudo -n /usr/bin/systemctl is-active --quiet sentinel-web.service
echo "Sentinel Web deployed at $target"

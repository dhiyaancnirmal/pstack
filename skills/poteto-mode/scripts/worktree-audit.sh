#!/usr/bin/env bash
# Read-only worktree prune audit. Classifies every git worktree by size, merge
# state, uncommitted work, remote/PR state, and the most recent chat that
# operated in it. Emits a table sorted by size with a suggested bucket. Never
# deletes anything; deletion stays a human-gated step in the playbook.
#
# Usage: worktree-audit.sh [-b|--base <ref>] [repo-path]
#   repo-path defaults to the current repo.
#   -b sets the ref the MERGED column checks against (e.g. origin/integration).
#   Without it the base is origin/HEAD, then origin/main, then origin/master.
#   origin/HEAD is the remote's default branch, not necessarily the branch PRs
#   merge into; pass -b when they differ.
set -u

base=""
while [ $# -gt 0 ]; do
	case "$1" in
	-b|--base) [ $# -ge 2 ] || { echo "error: $1 needs a ref" >&2; exit 2; }; base="$2"; shift 2 ;;
	-h|--help) sed -n '2,/^set -u/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
	-*) echo "error: unknown option: $1" >&2; exit 2 ;;
	*) break ;;
	esac
done

repo="${1:-$(git rev-parse --show-toplevel 2>/dev/null)}"
[ -z "$repo" ] && { echo "not in a git repo; pass a repo path" >&2; exit 1; }
cd "$repo" || exit 1
git rev-parse --git-dir >/dev/null 2>&1 || { echo "error: not a git repo: $repo" >&2; exit 1; }

# Main worktree is the first entry; everything else is a candidate.
main_wt=$(git worktree list --porcelain | awk '/^worktree /{print $2; exit}')

if [ -z "$base" ]; then
	for cand in "$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null)" origin/main origin/master; do
		[ -n "$cand" ] && git rev-parse --verify --quiet "$cand^{commit}" >/dev/null && { base="$cand"; break; }
	done
	[ -z "$base" ] && { echo "error: no base ref (origin/HEAD, origin/main, origin/master all missing); pass -b <ref>" >&2; exit 1; }
	echo "warn: no -b given; MERGED checks against $base" >&2
fi

# The base drives the merge check. The fetch is best-effort (stale is fine for
# a first pass) and runs before the check, since -b may name a branch not
# fetched yet. The explicit refspec creates it even in a single-branch clone.
case "$base" in
origin/*) git fetch origin "+refs/heads/${base#origin/}:refs/remotes/$base" --quiet 2>/dev/null \
	|| echo "warn: could not fetch $base; merged column may be stale" >&2 ;;
esac
git rev-parse --verify --quiet "$base^{commit}" >/dev/null 2>&1 || { echo "error: base ref not found: $base" >&2; exit 1; }

# GNU coreutils date uses -d @<epoch>; BSD/macOS date uses -r <epoch>.
if date -d "@0" '+%Y-%m-%d' >/dev/null 2>&1; then
	fmt_day() { date -d "@$1" '+%Y-%m-%d'; }
else
	fmt_day() { date -r "$1" '+%Y-%m-%d'; }
fi

# PR state by branch and BB thread metadata, fetched once. When BB thread
# history cannot be read completely, warn and keep merged worktrees in `review`
# instead of `safe`.
prs=$(mktemp)
threads=$(mktemp)
thread_pages=$(mktemp)
page=$(mktemp)
trap 'rm -f "$prs" "$threads" "$thread_pages" "$page"' EXIT
threads_complete=no
if command -v jq >/dev/null 2>&1; then
	if command -v origin >/dev/null 2>&1 \
		&& raw=$(origin pr list --author "@me" --state all --limit 1000 \
			--json number,status,headRef 2>/dev/null); then
		printf '%s' "$raw" | jq '[.[] | {number, state: .status, head: .headRef}]' > "$prs" 2>/dev/null
	elif command -v gh >/dev/null 2>&1 \
		&& raw=$(gh pr list --author "@me" --state all --limit 1000 \
			--json number,state,headRefName 2>/dev/null); then
		printf '%s' "$raw" | jq '[.[] | {number, state: (.state | ascii_downcase), head: .headRefName}]' > "$prs" 2>/dev/null
	fi
	if command -v bb >/dev/null 2>&1; then
		offset=0
		page_size=1000
		while :; do
			if ! bb thread list --include-archived --include-hidden --limit "$page_size" --offset "$offset" --json >"$page" 2>/dev/null; then
				echo "warn: bb thread list failed at offset $offset; thread recency incomplete — holding merged worktrees in review" >&2
				break
			fi
			if ! jq -e 'type == "array"' "$page" >/dev/null 2>&1; then
				echo "warn: bb thread list returned non-array JSON at offset $offset; thread recency incomplete — holding merged worktrees in review" >&2
				break
			fi
			jq -c '.[] | {environmentPath, updatedAt, archivedAt, pinnedAt}' "$page" >> "$thread_pages" 2>/dev/null || {
				echo "warn: failed to parse bb thread list page at offset $offset; holding merged worktrees in review" >&2
				break
			}
			count=$(jq 'length' "$page" 2>/dev/null || echo "")
			if [ -z "$count" ] || ! [ "$count" -ge 0 ] 2>/dev/null; then
				echo "warn: failed to read bb thread list page size at offset $offset; holding merged worktrees in review" >&2
				break
			fi
			if [ "$count" -lt "$page_size" ]; then
				threads_complete=yes
				break
			fi
			offset=$((offset + page_size))
		done
		jq -s '.' "$thread_pages" > "$threads" 2>/dev/null || {
			threads_complete=no
			echo "warn: failed to merge bb thread list pages; holding merged worktrees in review" >&2
		}
	else
		echo "warn: bb CLI not found; thread recency unavailable — holding merged worktrees in review" >&2
	fi
else
	echo "warn: jq not found; PR and BB thread checks skipped — holding merged worktrees in review" >&2
fi
[ -s "$prs" ] || echo "[]" > "$prs"
[ -s "$threads" ] || echo "[]" > "$threads"
now=$(date +%s)

echo "# base: $base"
printf "SIZE\tAGE\tMERGED\tDIRTY\tREMOTE\tPR\tLAST_CHAT\tBUCKET\tWORKTREE\n"

git worktree list --porcelain | awk '/^worktree /{print $2}' | while read -r wt; do
	[ "$wt" = "$main_wt" ] && continue

	size=$(du -sh "$wt" 2>/dev/null | awk '{print $1}')
	head=$(git -C "$wt" rev-parse HEAD 2>/dev/null)
	head_ts=$(git -C "$wt" log -1 --format='%ct' HEAD 2>/dev/null || echo 0)
	age=$([ "$head_ts" -gt 0 ] 2>/dev/null && echo "$(( (now - head_ts) / 86400 ))d" || echo "?")

	# Squash-merged branches are not ancestors of the base, so PR state is the
	# real signal; merge-base only catches fast-forward/rebase merges.
	git merge-base --is-ancestor "$head" "$base" 2>/dev/null && merged=YES || merged=no

	# Distinguish real WIP (tracked edits) from disposable untracked scratch.
	porcelain=$(git -C "$wt" status --porcelain 2>/dev/null)
	if [ -z "$porcelain" ]; then dirty=clean
	elif printf '%s\n' "$porcelain" | grep -qv '^??'; then
		dirty="wip:$(printf '%s\n' "$porcelain" | grep -cv '^??')"
	else dirty="scratch:$(printf '%s\n' "$porcelain" | grep -c '^??')"; fi

	branch=$(git -C "$wt" symbolic-ref --quiet --short HEAD 2>/dev/null || echo "")
	if [ -z "$branch" ]; then remote=detached
	elif git -C "$wt" show-ref --verify --quiet "refs/remotes/origin/$branch"; then
		[ "$(git -C "$wt" rev-parse "origin/$branch" 2>/dev/null)" = "$head" ] \
			&& remote=pushed \
			|| remote="ahead$(git -C "$wt" rev-list --count "origin/$branch..HEAD" 2>/dev/null)"
	else remote=no-remote; fi

	pr=$([ -n "$branch" ] && jq -r --arg b "$branch" \
		'.[] | select(.head==$b) | "#\(.number)/\(.state)"' "$prs" 2>/dev/null | head -1)
	[ -z "$pr" ] && pr="-"

	# Most recent BB thread whose environmentPath matches this worktree (never
	# reads raw provider JSONL/session files on disk). Match exact path or a
	# trailing "/" so glint-482 does not match glint-482-r37.
	last="-"; last_ts=0; pinned="no"
	if command -v jq >/dev/null 2>&1; then
		chat_info=$(jq -r --arg wt "${wt%/}" '
			def to_epoch:
				if type == "number" then (if . >= 100000000000 then (. / 1000 | floor) else floor end)
				elif type == "string" then (try fromdateiso8601 catch 0)
				else 0 end;
			[.[] | select(
				(.environmentPath // "" | sub("/+$"; "")) as $p
				| ($p == $wt) or ($p | startswith($wt + "/"))
			)]
			| if length == 0 then "0\tno"
			  else
			    (([.[].updatedAt | to_epoch] | max) // 0 | tostring)
			    + "\t"
			    + (if any(.[]; (.archivedAt == null) and (.pinnedAt != null)) then "yes" else "no" end)
			  end
		' "$threads" 2>/dev/null)
		if [ -n "$chat_info" ]; then
			last_ts=${chat_info%%	*}
			pinned=${chat_info#*	}
			if [ "$last_ts" -gt 0 ] 2>/dev/null; then
				last=$(fmt_day "$last_ts" 2>/dev/null || echo "-")
			fi
		fi
	fi
	if [ "$threads_complete" != "yes" ] && [ "$last" = "-" ]; then
		last="?"
	fi
	recent=$( { [ "$pinned" = "yes" ] || { [ "$last_ts" -gt 0 ] 2>/dev/null && [ $(( (now - last_ts) / 86400 )) -le 4 ]; }; } && echo yes || echo no)

	case "$dirty" in wip:*) bucket=hold-wip ;; *)
		case "$pr" in */open|*/draft) bucket=hold-open-pr ;; *)
			if [ "$recent" = yes ]; then bucket=verify-recent-chat
			elif [ "$threads_complete" = yes ] && { [ "$merged" = YES ] || [ "$pr" != "-" ]; }; then bucket=safe
			else bucket=review; fi ;;
		esac ;;
	esac

	printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n" \
		"$size" "$age" "$merged" "$dirty" "$remote" "$pr" "$last" "$bucket" "$wt"
done | sort -t$'\t' -k1,1 -rh

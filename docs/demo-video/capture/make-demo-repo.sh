set -e
R=$1; rm -rf "$R"; mkdir -p "$R"; cd "$R"; git init -q; git checkout -q -b main
T=1790000000; N=0
c() { T=$((T+${3:-15000})); N=$((N+1)); local em; em="$(echo "$2" | cut -d' ' -f1 | tr A-Z a-z)@example.com"; mkdir -p src docs
  for f in ${4:-src/app.js}; do seq 1 $((N*7 % 40 + 5)) | sed "s|^|// $1, line |" >> "$f"; done
  git add -A; GIT_AUTHOR_NAME="$2" GIT_AUTHOR_EMAIL="$em" GIT_COMMITTER_NAME="$2" GIT_COMMITTER_EMAIL="$em" GIT_AUTHOR_DATE="$T +0100" GIT_COMMITTER_DATE="$T +0100" git commit -q -m "$1"; }
m() { T=$((T+3000)); export GIT_AUTHOR_NAME="Alice Example" GIT_AUTHOR_EMAIL=alice@example.com GIT_COMMITTER_NAME="Alice Example" GIT_COMMITTER_EMAIL=alice@example.com GIT_AUTHOR_DATE="$T +0100" GIT_COMMITTER_DATE="$T +0100"
  git merge -q --no-ff -m "$2" "$1" >/dev/null 2>&1 || { git checkout -q --theirs . ; git add -A; git commit -q -m "$2"; }
  unset GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL GIT_AUTHOR_DATE GIT_COMMITTER_DATE; }
c "Initial commit" "Alice Example" 1 "README.md"; c "Add project README and license" "Alice Example" 15000 "README.md docs/LICENSE"; git tag v0.1.0
git checkout -q -b develop
feat() { git checkout -q -b "feature/$1" develop; c "$2" "$3" 40000 "src/$1.js"; c "$4" "$3" 30000 "src/$1.js src/$1.css docs/$1.md"; git tag "$5"; git checkout -q develop; m "feature/$1" "Merge feature/$1 into develop ($5)"; }
feat city-search "WIP: city search box" "Bob Example" "Add city search with autocomplete" v0.2.0
feat hourly-chart "Draft hourly temperature chart" "Carol Example" "Hourly forecast chart with zoom and tooltips" v0.3.0
feat offline-cache "Cache forecasts in IndexedDB" "Dan Example" "Offline mode: serve the last forecast when the network is down" v0.4.0
git checkout -q main; m develop "Merge develop into main (v0.4.0)"
git checkout -q -b feature/dark-mode develop; c "Dark mode: theme tokens" "Carol Example" 15000 "src/theme.css"; c "Dark mode: follow the system setting" "Carol Example" 15000 "src/theme.css src/settings.js"
git checkout -q develop; git checkout -q -b fix/timezone-dates; c "Fix dates shown in the wrong timezone after midnight" "Bob Example" 15000 "src/dates.js"; git checkout -q develop; m fix/timezone-dates "Merge fix/timezone-dates into develop"
m feature/dark-mode "Merge feature/dark-mode into develop (v0.5.0)"; git tag v0.5.0
git checkout -q main; m develop "Merge develop into main (v0.5.0)"
git checkout -q -b feature/weather-alerts develop; c "Severe weather alerts with push notifications" "Dan Example" 15000 "src/alerts.js"
git checkout -q -b feature/i18n main; c "Translate the UI to Italian and Dutch" "Bob Example" 15000 "src/i18n.js docs/translations.md"
git checkout -q main; git update-ref refs/remotes/origin/main HEAD; git update-ref refs/remotes/origin/develop develop
git log --oneline --all | wc -l
git show --stat --format=%s feature/offline-cache | tail -4

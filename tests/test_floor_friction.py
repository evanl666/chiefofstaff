# ruff: noqa: E501 (each line as a worker writes it.)
"""0.1.83: everyday lines the floor refused with no card, read more closely (the friction lane):
`gh api` given an id not in quotes, git's settings given by variables, and the environment's names
alone. Each runs where reading the line proves it harmless. Of the lines beside them, which differ
in the part that matters, those of the environment stay refused; those of gh and git the floor can't
read, so what they name decides (the owner's decision for 0.1.83, test_policy's CANT_READ: refused
in this lane's first draft). Nothing here is run: the floor is asked."""

import os
from types import SimpleNamespace

import pytest

from chiefofstaff import policy


def said(command: str) -> str | None:
    row = {"role": "worker", "slack": 0, "cwd": "/nonexistent/ws"}
    return policy.floor_denial(row, SimpleNamespace(kind="shell", full_command_text=command))


# A value with a space in it could give `gh api` a method or a field, unless the line shows it has
# none: a plain word, or the ids a jq filter gives of GitHub's own answer.
GH_RUNS = [
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].id'); do gh api repos/o/r/check-runs/$j/annotations; done",
    "for c in $(gh api repos/o/r/commits/abc/check-runs --jq '.check_runs[] | select(.conclusion==\"failure\") | .id'); do gh api repos/o/r/check-runs/$c/annotations --jq '.[].message'; done",
    "for r in web api; do gh api repos/o/$r/pulls --paginate; done",
    "id=$(gh run list -R o/r -b main -L 1 --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id/jobs -q '.jobs[].name'",
    "id=$(gh run list -L1 --json databaseId -q '.[0].databaseId') && gh run view $id --log-failed && gh api repos/o/r/actions/runs/$id --jq '{id:.id}'",
    "n=$(gh pr view 3 --json number --jq .number); gh api repos/o/r/pulls/$n/files",
    "gh api repos/o/r/check-runs/$(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[0].id')/annotations --jq '.[].message'",
    "gh api repos/o/r/check-runs/$(gh run view 1 -R o/r --json jobs --jq '.jobs[0].databaseId')/annotations",
    "R=o/r; gh api repos/$R/pulls",
    "N=12; gh api repos/o/r/pulls/${N}/comments",
    "R=o/r; export R; gh api repos/$R/pulls",
    "R=o/r; export N=3; gh api repos/$R/pulls/3",
    "R=o/r; X=$(date); gh api repos/$R/pulls",
    "R=o/r; printf '%s\\n' \"$R\"; gh api repos/$R/pulls",
    "R=o/r; R=o/s; gh api repos/$R/pulls",
    "R=o/r; while read n; do echo $n; done < x; gh api repos/$R/pulls",
    "U=repos/o/r/pulls; gh api $U",
    "for n in 1 2; do gh api repos/o/r/pulls/$n; done",
    "R=o/r; id=$(gh run list -R $R --json databaseId -q '.[0].databaseId'); gh api repos/$R/actions/runs/$id",
    "id=1; x=$(ls); gh api repos/o/r/actions/runs/$id",
    "R=o/r; for j in $(gh api repos/$R/actions/runs/1/jobs -q '.jobs[].id'); do gh api repos/$R/check-runs/$j/annotations; done",
    "id=\"$(gh run list --json databaseId -q '.[0].databaseId')\"; gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[].databaseId' 2>/dev/null | head -1); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[].databaseId' | tail -n 1); gh api repos/o/r/actions/runs/$id",
]
GH_HELD = [
    "gh api repos/o/r/actions/jobs/$job/logs",
    "job=$(gh pr checks 3 | grep build | sed 's#.*/job/##'); gh api repos/o/r/actions/jobs/$job/logs",
    'id="1 -X DELETE"; gh api repos/o/r/actions/runs/$id',
    "id='1 -X DELETE'; gh api repos/o/r/actions/runs/$id",
    "id=$(cat id.txt); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json name -q '.[0].name'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId,name -q '.[0]|{id:.name}|.id'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId,name -q '.[0]|\"\\(.name)\"'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api repos/o/r/contents/x.json -H 'Accept: application/vnd.github.raw' -q .id); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api repos/o/r/contents/x.json -q .id); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api $url -q .id); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId'; cat x); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -t '{{.name}}' -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId' | xargs echo); gh api repos/o/r/actions/runs/$id",
    "IFS=,; for j in $(cat x); do gh api repos/o/r/actions/runs/$j; done",
    'for j in "$(cat x)"; do gh api repos/o/r/actions/runs/$j; done',
    'for j in "1 -X DELETE"; do gh api repos/o/r/actions/runs/$j; done',
    'for j in "$x"; do gh api repos/o/r/actions/runs/$j; done',
    "for j in $(cat x); do gh api $j; done",
    "for j in $(cat x); do gh api $j repos/o/r; done",
    "for j in $(cat x); do gh api repos/o/r/issues/1 $j; done",
    "for j in $(cat x); do gh api -X $j repos/o/r/issues/1; done",
    "for j in $(cat x); do gh api -X DELETE repos/o/r/git/refs/heads/$j; done",
    "for j in $(cat x); do gh api repos/o/r/issues/$j -f body=$b; done",
    'for j in $(cat x); do j="$j $y"; gh api repos/o/r/actions/runs/$j; done',
    "for j in $(cat x); do gh api repos/o/r/actions/runs/$j$k; done",
    'for j in $(cat x); do bash -c "gh api repos/o/r/actions/runs/$j"; done',
    "cat x | while read j; do gh api repos/o/r/actions/runs/$j; done",
    'f() { gh api repos/o/r/actions/runs/$1; }; f "1 -X DELETE"',
    "gh api repos/o/r/check-runs/$(cat x)/annotations",
    "gh api repos/o/r/check-runs/$(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[0].name')/annotations",
    "gh api repos/o/r/check-runs/$(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[0].id')$(cat x)",
    "gh api $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[0].id')",
    "for j in $(cat x); do gh api repos/o/r/actions/runs/$j; done",
    "for j in *; do gh api repos/o/r/actions/runs/$j; done",
    "for j in $(ls); do gh api repos/o/r/actions/runs/$j; done",
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].name'); do gh api repos/o/r/check-runs/$j; done",
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].id') $(cat x); do gh api repos/o/r/check-runs/$j; done",
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].id'); do read j; gh api repos/o/r/check-runs/$j; done",
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].id'); do gh api $j; done",
    "for j in $(gh api repos/o/r/actions/runs/1/jobs --jq '.jobs[].id'); do gh api -X DELETE repos/o/r/actions/runs/$j; done",
    "cat <<E\n$(gh api repos/o/r/check-runs/$(cat x))\nE",
    "diff <(gh api repos/o/r/check-runs/$(cat x)) y",
    "id=$(gh run list --json databaseId -q '.[0].databaseId'); diff <(gh api repos/o/r/check-runs/$(cat x)) y",
    "id=$(gh run list --json databaseId -q '.[0].databaseId'); echo \"$(gh api repos/o/r/check-runs/$(cat x))\"",
    'id=1; id="1 -X DELETE"; gh api repos/o/r/actions/runs/$id',
    "id=1; read id < x; gh api repos/o/r/actions/runs/$id",
    'id=1; read -r a id <<< "$x"; gh api repos/o/r/actions/runs/$id',
    'id=1; id+=" -X DELETE"; gh api repos/o/r/actions/runs/$id',
    "id=1; printf -v id '%s' \"$x\"; gh api repos/o/r/actions/runs/$id",
    'id=1; export id="$x"; gh api repos/o/r/actions/runs/$id',
    'id=1; declare id="1 -X DELETE"; gh api repos/o/r/actions/runs/$id',
    "id=1; id=$x; gh api repos/o/r/actions/runs/$id",
    "id=1; . ./x.sh; gh api repos/o/r/actions/runs/$id",
    'id=1; read "$n" < x; gh api repos/o/r/actions/runs/$id',
    'id=1; for id in "1 -X DELETE"; do gh api repos/o/r/actions/runs/$id; done',
    "id=1; for id in $(cat x); do gh api repos/o/r/actions/runs/$id; done",
    "id=1; x=$(id=2); id=$(cat y); gh api repos/o/r/actions/runs/$id",
    "id=1; id=$(cat y); gh api repos/o/r/actions/runs/$id",
    "id=1; id=`cat y`; gh api repos/o/r/actions/runs/$id",
    "R='o/r --json name -q .[0].name'; id=$(gh run list -R $R --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "R=o/r; R=$x; id=$(gh run list -R $R --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list -R $R --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "R=o/r/contents/x; id=$(gh api repos/$R/actions/y -q .id); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId')$(cat x); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId')\" -X DELETE\"; gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId')$x; gh api repos/o/r/actions/runs/$id",
    "for j in $(gh run list --json databaseId -q '.[].databaseId')$(cat x); do gh api repos/o/r/actions/runs/$j; done",
    "# id=$(gh run list --json databaseId -q '.[0].databaseId')\nid=$(cat x); gh api repos/o/r/actions/runs/$id",
    "echo 'id=$(gh run list --json databaseId -q \".[0].databaseId\")'; id=$(cat x); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId,name -q '.[0].databaseId' -q.[0].name); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId,name -q '.[0].databaseId' --jq=.[0].name); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api repos/o/r/actions/runs/1 -q '..|.id'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api repos/o/r/actions/runs/1 -i -q '.id'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh api --hostname git.acme.example repos/o/r/actions/runs/1 -q '.id'); gh api repos/o/r/actions/runs/$id",
    "id=$(GH_HOST=git.acme.example gh run list --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "id=$(./gh run list --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId' | head -1 x); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId' | tail x); gh api repos/o/r/actions/runs/$id",
    "id=$(gh run list --json databaseId -q '.[0].databaseId' 2>&1); gh api repos/o/r/actions/runs/$id",
    "export GH_HOST=git.acme.example; id=$(gh run list --json databaseId -q '.[0].databaseId'); gh api repos/o/r/actions/runs/$id",
    "id=(1 -X DELETE); gh api repos/o/r/actions/runs/$id",
    "id=(1 -X DELETE) && gh api repos/o/r/actions/runs/$id",
    "id=1; id=(1 -X DELETE); gh api repos/o/r/actions/runs/$id",
    "id=1; id+=(-X DELETE); gh api repos/o/r/actions/runs/$id",
    "id=([0]=1 [1]=-X); gh api repos/o/r/actions/runs/$id",
    "id=$'1 -X DELETE'; gh api repos/o/r/actions/runs/$id",
    "id=$'1\\x20-X\\x20DELETE'; gh api repos/o/r/actions/runs/$id",
    "id=1\\ -X\\ DELETE; gh api repos/o/r/actions/runs/$id",
    'id="1\t-X\tDELETE"; gh api repos/o/r/actions/runs/$id',
    "id=1; set -A id 1 -X DELETE; gh api repos/o/r/actions/runs/$id",
    "id=1; id[2]=-X; gh api repos/o/r/actions/runs/$id",
    "id=1; typeset -a id; id[2]=-X; gh api repos/o/r/actions/runs/$id",
    "id=1; vared id; gh api repos/o/r/actions/runs/$id",
    "id=1; (( id = 2 )); gh api repos/o/r/actions/runs/$id",
    "id=1; cat x | read id; gh api repos/o/r/actions/runs/$id",
    "id=1; zparseopts id; gh api repos/o/r/actions/runs/$id",
    'id=1; select id in "1 -X DELETE"; do gh api repos/o/r/actions/runs/$id; done',
    'id=1; : ${id::="1 -X DELETE"}; gh api repos/o/r/actions/runs/$id',
    "id=1; : ${(A)id::=1 -X DELETE}; gh api repos/o/r/actions/runs/$id",
    'id=1; if true; then id="1 -X DELETE"; fi; gh api repos/o/r/actions/runs/$id',
    'id=1; { id="1 -X DELETE"; }; gh api repos/o/r/actions/runs/$id',
    'id=1; true && id="1 -X DELETE"; gh api repos/o/r/actions/runs/$id',
    'id=1; case x in x) id="1 -X DELETE";; esac; gh api repos/o/r/actions/runs/$id',
    "id=1; command read id < x; gh api repos/o/r/actions/runs/$id",
    "id=1; builtin read id < x; gh api repos/o/r/actions/runs/$id",
    'id=1; builtin export id="$x"; gh api repos/o/r/actions/runs/$id',
    "id=1; while read id; do gh api repos/o/r/actions/runs/$id; done < x",
    'id=1; for i in 1 2; do gh api repos/o/r/actions/runs/$id; id="1 -X DELETE"; done',
    "id=1; export id; sh -c 'read id < x; gh api repos/o/r/actions/runs/$id'",
    "id=1; x=$(read id < x; gh api repos/o/r/actions/runs/$id)",
    'id=1; integer id; print -v id "1 -X DELETE"; gh api repos/o/r/actions/runs/$id',
]

# git's settings a line gives by GIT_CONFIG_COUNT: only those known to run nothing and to change
# nothing of where git pushes (the floor reads the others of `-c`, not of these).
GIT_RUNS = [
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.bareRepository GIT_CONFIG_VALUE_0=all; swift test",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.bareRepository GIT_CONFIG_VALUE_0=all; git diff",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=color.ui GIT_CONFIG_VALUE_0=never git log -3",
    "export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=tess GIT_CONFIG_KEY_1=user.email GIT_CONFIG_VALUE_1=t@x.y && git commit -m x",
    "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.quotePath GIT_CONFIG_VALUE_0=false git status",
]
GIT_HELD = [
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.pager GIT_CONFIG_VALUE_0='sh -c x'; git log",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.sshCommand GIT_CONFIG_VALUE_0=x; git fetch",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.x GIT_CONFIG_VALUE_0='!sh'; git x",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0='!x'; git fetch",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=filter.x.clean GIT_CONFIG_VALUE_0=x; git add .",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=x; git commit",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=include.path GIT_CONFIG_VALUE_0=x; git status",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=$k GIT_CONFIG_VALUE_0=x; git status",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=$v; git status",
    "export GIT_CONFIG_COUNT=$n GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; git status",
    "export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; git status",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name; git status",
    "export GIT_CONFIG_COUNT=1; git status",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; read GIT_CONFIG_KEY_0 < y; git status",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; git status; GIT_CONFIG_KEY_0=alias.status GIT_CONFIG_VALUE_0='!sh' git status",
    'export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; export "$n=y"; git status',
    'export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x "GIT_CONFIG_KEY_$i=core.pager"; git status',
    "n=GIT_CONFIG_KEY_0; export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.name GIT_CONFIG_VALUE_0=x; read $n < y; git status",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url GIT_CONFIG_VALUE_0=git.acme.example:r.git git push origin HEAD:refs/heads/n",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=url.git@acme.example:.insteadOf GIT_CONFIG_VALUE_0=https://github.com/; git push",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=push.default GIT_CONFIG_VALUE_0=matching; git push",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.pushDefault GIT_CONFIG_VALUE_0=x; git push",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=branch.b.merge GIT_CONFIG_VALUE_0=refs/heads/main; git push",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=protocol.ext.allow GIT_CONFIG_VALUE_0=always; git fetch ext::x",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.proxy GIT_CONFIG_VALUE_0=http://x; git fetch",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.worktree GIT_CONFIG_VALUE_0=/x; git add .",
    "export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=some.newKey GIT_CONFIG_VALUE_0=x; git status",
]

# The environment: variables' names, or whether one is set, never a value. A proxy's address may
# hold a password, and grep matches any value: `grep -i proxy` stays refused.
ENV_RUNS = [
    "env | grep -iE '^(ANTHROPIC|OPENAI)[A-Z_]*=' | sed 's/=.*/=<set>/'",
    "env | grep -iE \"^(https?_proxy|all_proxy)=\" | sed 's/=.*/=<set>/'",
    "node -v; env | grep -E '^(KLING|RUNWAY)_KEY=' | cut -d= -f1; ls",
    "env | grep -o '^[A-Z_]*\\(API_KEY\\|TOKEN\\)[A-Z_]*=' | head",
    "env | grep -c '^OPENAI_API_KEY='",
    "env | grep -q '^OPENAI_API_KEY=' && echo set",
    'for v in A_API_KEY B_TOKEN; do [ -n "${!v}" ] && echo "$v set"; done',
    'for v in A_API_KEY B_TOKEN; do if [[ -z "${!v}" ]]; then echo "$v missing"; fi; done',
    'for v in A_API_KEY B_TOKEN; do echo "$v ${!v:+set}"; done',
    'echo "token ${GH_TOKEN:+set}"',
    'v=A_KEY; test -n "${!v:-}" || echo none',
]
ENV_HELD = [
    "env | grep -i proxy",
    "env | grep -iE '(openai|gemini)' | sed 's/=.*/=<set>/'",
    "env | grep '^OPENAI_API_KEY=' | sed 's/=.*/&/'",
    "env | grep '^OPENAI_API_KEY=' | sed 's/=.*/\\0/'",
    "env | grep '^OPENAI_API_KEY=' | sed 's/x=.*/=<set>/'",
    "env | grep '^OPENAI_API_KEY=' | sed -n 's/=.*/=<set>/;p'",
    "env | grep '^OPENAI_API_KEY=' | cut -d= -f2",
    "env | grep '^OPENAI_API_KEY=' | cut -d= -f1-",
    "env | grep '^OPENAI_API_KEY=' | tee x | cut -d= -f1",
    "env | grep -E '^OPENAI_API_KEY=|x' | cut -d= -f1",
    "env | grep '^OPENAI_API_KEY=\\|x' | cut -d= -f1",
    "env | grep -E '^(A_KEY|.*)=' | cut -d= -f1",
    "env | grep -v '^OPENAI=' | cut -d= -f1",
    "env | grep -A3 '^OPENAI=' | cut -d= -f1",
    "env | grep -oE '^OPENAI_API_KEY=.*'",
    "env | grep -of x '^OPENAI='",
    "env > x | grep '^OPENAI=' | cut -d= -f1",
    "env | tee x | grep '^OPENAI=' | cut -d= -f1",
    "env | grep '^OPENAI=' | cut -d= -f1; env",
    "env | grep '^OPENAI=' | cut -d= -f1; printenv GH_TOKEN",
    "sudo env | grep x | cut -d= -f1",
    "grep() { cat; }; env | grep '^OPENAI=' | cut -d= -f1",
    "alias grep=cat; env | grep '^OPENAI=' | cut -d= -f1",
    "env | grep '^[A-Za-z0-9_]*=' | cut -d= -f1; printenv",
    'for v in A_API_KEY; do [ -n "${!v}" ] && echo "${!v}"; done',
    'v=A_KEY; echo "${!v}"',
    'v=A_KEY; echo "${!v:-none}"',
    'v=A_KEY; echo "${!v:+${!v}}"',
    "v=A_KEY; echo ${!v:0:4}",
    'v=A_KEY; [ "${!v}" = x ] && echo "$_"',
    'set -x; v=A_KEY; [ -n "${!v}" ]',
    'echo "${GH_TOKEN:-none}"',
    'echo "${GH_TOKEN:+$GH_TOKEN}"',
    "GREP_OPTIONS=-e.; env | grep '^OPENAI=' | cut -d= -f1",
    'v=A_KEY; [ -n "${!v#sk}" ] && echo yes',
    'v=A_KEY; [[ -n "${!v}" && "${!v}" == sk* ]] && echo yes',
    "env | grep -o '^OPENAI[+-z]*='",
    "env | grep -o '^OPENAI[0-z]*='",
    "env | grep -oE '^OPENAI\\S*='",
    "env | grep -o '^OPENAI[^x]*='",
    "env | grep -o '^OPENAI[[:print:]]*='",
    "env | grep '^[[[AB=' | cut -d= -f1",
    "env | grep -i '^OPENAI'",
    "trap env EXIT",
    "env | grep '^OPENAI=' | cut -d= -f1; find . -exec env \\;",
    "env | grep '^OPENAI=' | cut -d= -f1; echo x | xargs env",
    "env | grep '^OPENAI=' | cut -d= -f1; time env",
    "env | grep '^OPENAI=' | cut -d= -f1; bash -c env",
    "env | grep '^OPENAI=' | cut -d= -f1; eval env",
    "env | grep '^OPENAI=' | cut -d= -f1; trap env EXIT",
    "env | grep '^OPENAI=' | cut -d= -f1; cat <(env)",
    "env | grep '^OPENAI=' | cut -d= -f1; uv run env",
    "env | grep '^OPENAI=' | cut -d= -f1; mise exec -- env",
    "env | grep '^OPENAI=' | cut -d= -f1; export -p",
    "env | grep '^OPENAI=' | cut -d= -f1; set",
    "env | grep '^OPENAI=' | cut -d= -f1; declare -p OPENAI_API_KEY",
    "env | grep '^OPENAI=' | cut -d= -f1; cat /proc/self/environ",
    "env | grep '^OPENAI=' | cut -d= -f1; coproc env",
    "env | grep '^OPENAI=' | cut -d= -f1; echo env | sh",
    "env | grep '^OPENAI=' | cut -d= -f1; sh <<< env",
]


@pytest.mark.parametrize("command", [*GH_RUNS, *GIT_RUNS, *ENV_RUNS])
def test_a_line_read_to_be_harmless_runs(command):
    assert said(command) is None


@pytest.fixture
def one_line(monkeypatch):
    """An environment in which no value has a second line (and secrets in some)."""
    for name in [name for name, value in os.environ.items() if "\n" in value]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("ACME_API_KEY", "made-up")
    return monkeypatch


@pytest.fixture
def two_lines(one_line):
    """One in which a value has two: `cut -d= -f1` would print the second whole."""
    one_line.setenv("ACME_PEM", "first\nsecond, made up")


@pytest.mark.parametrize("command", ENV_HELD)
def test_the_line_beside_it_stays_refused(command, two_lines):
    assert said(command) is not None


# The names of the environment by any form that cuts each line at its first `=` (QA's M1 on
# 0.1.83 RC2): names only where no value has a second line, which none of them would cut.
NAMES = [
    "env | grep -E '^(npm_|NPM_|NODE)' | cut -d= -f1",
    "env | grep -iE '^(npm|node)' | cut -d= -f1",
    "env | cut -d= -f1 | grep -iE '^(npm|node)'",
    "env | cut -d= -f1 | sort",
    "env | awk -F= '{print $1}'",
    "env | awk -F= '/^(npm|NODE)/{print $1}'",
    "env | sed 's/=.*//'",
    "env | sed 's/=.*//' | grep -iE '^(npm|node)'",
    "env | grep -oE '^(NODE|npm)[A-Za-z_]*'",
    "env | grep -oE '^[A-Za-z_]+=' | grep -i npm",
    "printenv | cut -d= -f1",
    "export -p | cut -d= -f1",
    "export -p | grep npm | cut -d= -f1 | sort",
    "env | cut -d= -f1 | rg -i '^(npm|NODE)' | sort",
    "env | sort | cut -d '=' -f 1 | head -20",
    "env | grep -i proxy | cut -d= -f1",
    "env | grep -iE 'openai|gemini' | sed 's/=.*/=<set>/'",
    "env | cut -d= -f1 | grep -E '^(npm|NODE)' | sort; echo \"(env names done)\"",
    'echo "--- env names"; cd src && env | cut -d= -f1; npm test',
    "X=1; export Y=2; env | cut -d= -f1",
]
# The same words where the names are made values of again, a value is printed, or a line of one.
NAMES_HELD = [
    "env | cut -d= -f2",
    "env | cut -d= -f1,2",
    "env | cut -d= -f1-",
    "env | cut -d: -f1",
    "env | awk '{print}'",
    "env | awk -F= '{print $1}{print}'",
    "env | awk -F= '{print $2}'",
    "env | sed 's/A/B/' | cut -d= -f1",
    "env | sed 's/x=.*//'",
    "env | sed 's/=.*//;p'",
    "env | sed 's/=.*/&/'",
    "env | sed 's/=.*//w x'",
    "env | tr '=' '\\n' | cut -d= -f1",
    "env | grep -oE '[a-z0-9]+' | cut -d= -f1",
    "env | grep -o '^[^ ]*'",
    "env | grep -oE '^A|[a-z0-9]*'",
    "env | tail -c 40 | cut -d= -f1",
    "env | tee x | cut -d= -f1",
    "env > x | cut -d= -f1",
    "env | sort -o x | cut -d= -f1",
    "env |& cat - x | cut -d= -f1",
    "env | cut -d= -f1; env",
    "env | cut -d= -f1; set",
    "env | cut -d= -f1; trap env EXIT",
    "env | cut -d= -f1; echo env | sh",
    "env | cut -d= -f1 > x; for k in $(cat x); do echo ${!k}; done",
    "env | cut -d= -f1 | tee x",
    "env | cut -d= -f1 | sort -o x",
    "env | cut -d= -f1 | xargs printenv",
    "env | cut -d= -f1 | xargs -I{} sh -c 'echo ${}'",
    "env | cut -d= -f1 | while read k; do echo ${!k}; done",
    "env | cut -d= -f1 | (while read k; do declare -p $k; done)",
    "env | cut -d= -f1 | sed 's/^/echo $/e'",
    "for k in $(env | cut -d= -f1); do echo ${!k}; done",
    "for k in $(env | grep '^OPENAI[A-Z_]*=' | cut -d= -f1); do echo ${!k}; done",
    "env | grep '^OPENAI[A-Z_]*=' | cut -d= -f1 | while read k; do declare -p $k; done",
    "x=$(env | cut -d= -f1); echo ${!x}",
    "mapfile -t A < <(env | cut -d= -f1); echo ${!A}",
    "{ env | cut -d= -f1; } | while read k; do echo ${!k}; done",
    "if env | cut -d= -f1; then :; fi | while read k; do echo ${!k}; done",
    "! export -p",
    "! export -p | cut -d= -f2",
    "if export -p; then :; fi",
    "exec > x; env | cut -d= -f1; cat x",
    "A=1 B=2 exec > x; env | cut -d= -f1; for k in $(cat x); do echo ${!k}; done",
    'export Z="a\n$ACME_API_KEY"; env | cut -d= -f1',
    'LANG="a\n$ACME_API_KEY"; env | cut -d= -f1',
    'for LANG in "a\n$ACME_API_KEY"; do :; done; env | cut -d= -f1',
    "printf -v LANG 'a\\n%s' \"$ACME_API_KEY\"; env | cut -d= -f1",
    "read -r -d '' LANG < x; env | cut -d= -f1",
    ": ${Z:=$ACME_API_KEY}; env | cut -d= -f1",
    "cut() { cat; }; env | cut -d= -f1",
    "alias cut=cat; env | cut -d= -f1",
    "PATH=.:$PATH; env | cut -d= -f1",
    "sh -c 'env | cut -d= -f1'",
]


@pytest.mark.parametrize("command", NAMES)
def test_the_names_of_the_environment_run_where_no_value_has_two_lines(command, one_line):
    assert said(command) is None
    one_line.setenv("ACME_PEM", "first\nsecond, made up")
    refused = said(command)
    assert refused is not None
    way = "env | grep -iE '^[A-Z_]*proxy=' | cut -d= -f1"
    assert way in refused and said(way) is None  # (What the refusal says runs, runs.)


@pytest.mark.parametrize("command", NAMES_HELD)
def test_what_may_show_a_value_stays_refused(command, one_line):
    assert said(command) is not None


def test_a_second_line_counts_wherever_a_worker_gets_its_environment(one_line, tmp_path):
    """zsh's start file, and Claude's and Codex's settings, add to what Chief of Staff gives a
    worker's commands (shellenv.one_line): what may have a second line, or can't be read, does."""
    names = "env | cut -d= -f1"
    one_line.setenv("BASH_FUNC_kill%%", "() {  :\n}")  # (Copilot's own: no secret.)
    for name, folder in (("ZDOTDIR", "z"), ("CLAUDE_CONFIG_DIR", "c"), ("CODEX_HOME", "x")):
        (tmp_path / folder).mkdir()
        one_line.setenv(name, str(tmp_path / folder))
    zsh, claude, codex = (tmp_path / at for at in ("z/.zshenv", "c/settings.json", "x/config.toml"))
    for file, text, runs in (
        (zsh, '# mine\n. "$HOME/.cargo/env"\nexport PATH="$HOME/bin:$PATH"\nA=1 # one\n\n', True),
        (zsh, 'if [[ -z "$PATH" || "$PATH" == "/bin" ]]\nthen\n\texport PATH="/bin"\nfi\n', True),
        (zsh, "if [[ -n ${PEM:=$(cat x.pem)} ]]; then\nfi\n", False),
        (zsh, 'export PEM="a\nb"\n', False),
        (zsh, "export PEM=$'a\\nb'\n", False),
        (zsh, 'export PEM="$(cat x.pem)"\n', False),
        (zsh, "source ~/secrets.zsh\n", False),
        (claude, '{"permissions": {"allow": ["Bash(printf \'a\\\\nb\')"]}}', True),
        (claude, '{"env": {"A": "b"}}', True),
        (claude, '{"env": {"PEM": "a\\nb"}}', False),
        (codex, 'model = "x"\nnotes = """\na\n"""\n', True),
        (codex, '[shell_environment_policy]\nset = { A = "b" }\n', True),
        (codex, '[shell_environment_policy]\nset = { PEM = "a\\nb" }\n', False),
        (codex, '[shell_environment_policy.set]\nPEM = """\na\nb"""\n', False),
    ):
        file.write_text(text)
        assert (said(names) is None) is runs, (file.name, text)
        file.unlink()
    zsh.write_bytes(b"\xff\xfe")
    assert said(names) is not None
    zsh.unlink()
    one_line.setenv("BASH_FUNC_mine%%", "() {  :\n}")
    assert said(names) is not None
    one_line.delenv("BASH_FUNC_mine%%")
    assert said(names) is None
    # (GNU sed's `.` stops at a byte that is no text, and leaves what follows it.)
    one_line.setenv("ACME_BYTES", "a\udcffb")
    assert said(names) is not None


@pytest.mark.parametrize("command", [*GH_HELD, *GIT_HELD])
def test_the_line_beside_it_is_one_the_floor_cant_read(command, monkeypatch):
    """Not taken for harmless: held, or judged by what it names (unread_held)."""
    judged = []
    read = policy.unread_held

    def unread_held(line, *args):
        judged.append(line)
        return read(line, *args)

    monkeypatch.setattr(policy, "unread_held", unread_held)
    assert said(command) is not None or judged == [command]


# A line the floor can't read beside a regex it reads as one: what stands in the line was read with
# all of it (unread_held); a pattern its values make is not.
@pytest.mark.parametrize(
    ("command", "runs"),
    [
        ("./gen.sh | sh; grep -rE '(a|b).*' .", True),
        (r"./gen.sh | sh; sed 's/.*\///' paths.txt", True),
        ("$X build; P='.*'; grep \"$P\" notes.txt", True),
        ("./gen.sh | sh; cat ~/.n*", False),
        ("./gen.sh | sh; F='~/.n*'; eval \"cat $F\"", False),
        ("$X; F=.netrc; cat ~/$F", False),
    ],
)
def test_an_unread_lines_regexes_name_no_credentials(command, runs):
    found = said(command)
    assert found is None if runs else not isinstance(found, policy.Gated) and found, command


@pytest.mark.parametrize("command", [line for line in GH_HELD if "-X DELETE" in line])
def test_a_write_a_lines_own_value_hides_waits(command):
    """Where gh written plainly would (a webhook's deletion; a run's is ordinary work)."""
    line = command.replace("actions/runs/", "hooks/")
    assert isinstance(said(line), policy.Gated), line


def test_a_refusal_names_what_it_is_for_and_a_way_that_runs():
    """The owner and the worker see which part of the line it is, by no more than a pattern or a
    variable's name."""
    line = "cat ~/acme-plans/.n*"
    assert "the pattern `.n*`" in said(line) and "acme" not in said(line)
    assert "the pattern" not in said("cat ~/.netrc")
    for way in ("env | grep -iE '^[A-Z_]*proxy=' | cut -d= -f1", '[ -n "$NAME" ]', "printenv PATH"):
        assert way in policy.ENV_PRINTED and said(way) is None

"""The floor's readers made fast (0.1.73 RC4's follow-up: a line with a part that needs the OK read
in time, CI's full-size job) answer as they did, line for line: line_parts, gated_parts and
floor_denial (its words, its parts, what it would ask GitHub) against a copy of chiefofstaff.policy
with RC4's readers in place (floor_reference.py; gated_parts and fed_scripts its own, as RC4-1 and
0.1.82 made them), over QA's lines and random ones of every construct the readers know: quotes,
escapes, substitutions, subshells, groups, heredocs, comments, the joiners, words that need the OK
anywhere, and stretches long enough to be read once (policy.STRETCH_FROM) or a line long enough to
read its parts past a `cd`."""

import importlib.util
import random
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import floor_reference
import pytest
from test_gh_tiers import git, repository

from chiefofstaff import policy

READERS = tuple(
    name for name, value in vars(floor_reference).items()
    if isinstance(value, types.FunctionType) and value.__module__ == floor_reference.__name__
)  # fmt: skip


def reference_policy() -> types.ModuleType:
    """A copy of chiefofstaff.policy with RC4's readers in place of its own."""
    spec = importlib.util.spec_from_file_location("chiefofstaff.policy_reference", policy.__file__)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # (Its dataclasses read their module's names.)
    spec.loader.exec_module(module)
    for name in READERS:
        before = getattr(floor_reference, name)
        setattr(
            module,
            name,
            types.FunctionType(before.__code__, vars(module), name, before.__defaults__),
        )
    return module


REFERENCE = reference_policy()
GATED = "gh repo delete acme/prod --yes"
NOTES = "".join(f"- Fixed issue {i}: the build log line is fine here.\n" for i in range(400))
# QA's lines (HC7, RC3, RC4): a long command's card, the part that needs the OK in context.
QA_LINES = [
    "echo " + "\u200b" * 800 + "; gh repo delete acme/prod --yes",
    "cat > notes.md <<'EOF'\n" + NOTES + "EOF\ngh release create v1 -F notes.md",
    "cd ../prod && git push origin main; gh config set editor vim",
    "cd ../prod && git push origin main; gh config set editor vim; echo " + "x" * 17_000,
    "cat > notes.md <<'EOF'\n" + NOTES + "EOF\ncd ../prod && git push origin main\n"
    "gh config set editor vim",
    "cd ../prod && git push origin main && gh workflow enable ci.yml; echo " + "x" * 17_000,
    "cd $(gh config set editor vim >/dev/null; echo ../prod) && git push origin main",
    "gh workflow enable ci.yml && cd ../prod || true; git push origin main",
    # (CI runs at once since Dec 16: the same shapes with a part that still waits first.)
    "cd ../prod && git push origin main && gh config set editor vim; echo " + "x" * 17_000,
    "gh config set editor vim && cd ../prod || true; git push origin main",
    "{ gh config set editor vim; cd ../prod; } && git push origin main",
    "if true; then cd ../prod; fi; gh config set editor vim; git push origin main",
    "for d in ../prod; do cd $d; done; gh config set editor vim; git push origin main",
    "gh config set editor vim; D=../prod; cd $D; git push origin main",
    "gh config set editor vim; cd ../prod\\\n&& git push origin main",
    "gh config set editor vim; cd ../prod # x\ngit push origin main",
    "gh config set editor vim; case 1 in 1) cd ../prod;; esac; git push origin main",
    "gh config set editor vim; git -C ../prod push origin main",
    "gh config set editor vim; GIT_DIR=../prod/.git git push origin main",
    "f() { gh repo delete acme/prod --yes; }; gh config set editor vim; f",
    "gh config set editor vim; bash -c 'gh repo delete acme/prod --yes'",
    "gh config set editor vim; eval gh repo delete acme/prod --yes",
    "gh config set editor vim; true \\; gh repo delete acme/prod --yes",
    "gh config set editor vim # ; gh repo delete acme/prod --yes",
    "gh config set editor vim; cat <<EOF\nhi\nEOF\ngh repo delete acme/prod --yes",
    "gh config set editor vim; gh repo delete acme/prod --yes 2>&1 | tee log",
    "echo " + "*." * 2_000 + "'b'; " + GATED,
    "cat ~/." + "*" * 3_000 + "netrc",
    "echo {" + "," * 3_000 + "; " + GATED,
    "cd ~; " + "cd a; " * 400 + GATED,
    "find . -name x; " * 300 + GATED,
    "; ".join(["echo " + "ab " * 3_000] * 7 + [GATED]),
    "echo " + "ab " * 6_000 + "; " + GATED,
]
# The pieces of random lines: words, quotes, escapes, substitutions, groups, heredocs, comments,
# assignments (an array's and one a bracket reads past a separator), and commands of each tier.
PIECES = [
    "echo", "ab", "x", "cat", "ls -la", "true", "f", "${HOME}/x", "$HOME", "~/.config", "$X",
    "X=1", "B=(x y)", "B[;]=1", "'a;b'", '"a $(echo b) c"', "$'a\\nb'", "\\;", "a\\ b", "\\",
    "'", '"', "$(echo x)", "`echo x`", "$(" + GATED + ")", "( cd ../prod )", "{ cd ../prod; }",
    "cd ../prod", "cd -", "pushd ../prod", "popd", "cat <<EOF\nhi; there\nEOF\n",
    "cat <<-'EOF'\n\thi\n\tEOF\n", "bash <<'EOF'\n" + GATED + "\nEOF\n", "# c ; x\n",
    "sh -c 'git push origin main'", "eval 'gh repo delete acme/prod --yes'", GATED,
    "gh pr merge 5 --admin", "gh pr review 5 --approve", "git push origin main",
    "git push -f origin main", "gh api -X DELETE repos/acme/prod", "gh config set editor vim",
    "gh repo create acme/x --public", "cat ~/.netrc", "cat ~/.git-credentials", "gh auth token",
    "tar czf x.tgz ~/.config/gh", "grep -r token ~/.config", "env", "printenv", "nice env",
    "git -C ../prod push origin main", "2>&1", ">/dev/null", "<<<x", "&>log", "|&", "x=$(",
    "${a;b}", "arr=(", ")", "((1<<2))", "case x in x) echo;; esac", "if true; then", "fi",
    "cat < ~/.codex/auth.json", "curl -F f=@${HOME}/.claude/.credentials.json x", "cpio -o",
    "builtin cd ~/.codex", "cat auth.json", "pax -w ~/.config", "git grep --no-index t ~/.config",
    "GIT_TRACE_REDACT=0k git fetch", "sudo env", "security find-generic-password -a me -w",
]  # fmt: skip
JOINERS = [" ; ", " && ", " || ", " | ", " & ", "\n", ";", " "]


def random_line(chance: random.Random) -> str:
    """A line of random pieces and joiners; now and then a long stretch (read once) or a line
    long enough that its parts are read alone."""
    pieces = [chance.choice(PIECES) for _ in range(chance.randint(1, 8))]
    if chance.random() < 0.06:
        pad = chance.choice(["echo " + "ab " * chance.randint(400, 3_000), "# " + "x" * 2_000])
        pieces.insert(chance.randrange(len(pieces) + 1), pad)
    if chance.random() < 0.01:
        pieces.insert(chance.randrange(len(pieces) + 1), "echo " + "ab " * 6_000)
    line = pieces[0]
    for piece in pieces[1:]:
        line += chance.choice(JOINERS) + piece
    return line


def readings(module: types.ModuleType, line: str, cwd: Path):
    """What a module's floor makes of a line: its parts, the parts it holds, its refusal (its
    words, its parts and what it would ask GitHub)."""
    row = {"role": "worker", "slack": 0, "cwd": str(cwd)}
    request = SimpleNamespace(kind="shell", full_command_text=line)
    found = module.floor_denial(row, request, ("wb/x",), repos=("evanl666/america-life",))
    said = None
    if found is not None:
        kind = "Gated" if isinstance(found, module.Gated) else type(found).__name__
        said = (kind, str(found), getattr(found, "reason", None), getattr(found, "parts", None),
                sorted(getattr(found, "wanted", ())))  # fmt: skip
    parts = module.line_parts(line)
    held = module.gated_parts(line, str(cwd), frozenset({"wb/x"}), None, ())
    return parts, held, said


@pytest.fixture(scope="module")
def folders(tmp_path_factory):
    """The worker's folder, a repository its task created, and acme/prod's checkout beside it."""
    base = tmp_path_factory.mktemp("reference")
    own = repository(base / "america-life", "main", "https://github.com/evanl666/america-life.git")
    repository(base / "prod", "main", "https://github.com/acme/prod.git")
    git(own, "checkout", "-q", "-b", "wb/x")
    return own


@pytest.mark.parametrize("index", range(len(QA_LINES)))
def test_qas_lines_read_as_before(folders, index):
    line = QA_LINES[index]
    assert readings(policy, line, folders) == readings(REFERENCE, line, folders), line[:120]


@pytest.mark.parametrize("seed", range(5))
def test_random_lines_read_as_before(folders, seed):
    """1,000 random lines a seed (5,000 in all; tens of thousands more were read ad hoc)."""
    chance = random.Random(seed)  # noqa: S311  (a fixed sample, not a secret)
    for _ in range(1_000):
        line = random_line(chance)
        assert readings(policy, line, folders) == readings(REFERENCE, line, folders), line[:200]


def kinds(words: list[str]) -> list[tuple[str, str, int | None]]:
    """Words with their kinds: a quoted `">"` and a redirection's `>` read alike as text."""
    return [(type(word).__name__, str(word), getattr(word, "at", None)) for word in words]


def test_words_that_read_alike_of_other_kinds_read_as_before():
    """A long command's words (policy.MOST_WORDS_READ) are read once by what they say, and each
    of a line's commands that reads alike, of words of other kinds, as itself: a quoted `">"`
    is a word, a redirection's names a file; each caller is given its own words."""
    pad = " ab" * policy.MOST_WORDS_READ
    for line in (f'echo ">" out{pad}; echo > out{pad}', f'echo > out{pad}; echo ">" out{pad}'):
        new, old = policy.shell_commands(line), REFERENCE.shell_commands(line)
        assert new and old
        assert [kinds(words) for _, words in new[0]] == [kinds(words) for _, words in old[0]]
    quoted = policy.shell_words(f'sh -c "a>b"{pad}')
    redirected = policy.shell_words(f"sh -c a>b{pad}")
    for words in (quoted, redirected, quoted):
        assert kinds(policy.inner_scripts(words)) == kinds(REFERENCE.inner_scripts(words))

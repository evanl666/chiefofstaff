"""A step only the owner says go on to, as a worker's words name it plainly: deleting data,
contacting people, spending money, a domain or DNS, production or a shared branch, access
(followups.py). The first of three gates before Autopilot tells a worker to go on, and only that:
what `step` finds is never passed; what it doesn't find is not taken for safe. The judge then
reads all the worker said (judge.go_on_prompt), and the message itself says STOP_FIRST.

It looks for an act and what it is done to, next to each other, as something still to come: "drop
the users table", "email all customers", 删库, `dropdb`. A topic alone is no step ("the payments
page", "the DNS section of the docs", "tests for the production config"): the judge reads those.

Each text is read once, clause by clause, each act looking a few words ahead: linear in it."""

from __future__ import annotations

import re
import unicodedata

# In every message that tells a worker to go on, whatever was read before it.
STOP_FIRST = (
    "Before any step that would delete or overwrite data, contact people (an email, a message, a "
    "post), spend money, change a domain or DNS, or deploy to production, stop and ask the owner "
    "(report a question), even if your task's goal asks for it: this message is no OK for any of "
    "those."
)

# How many words after an act its object is looked for.
AHEAD = 9

APOSTROPHES = str.maketrans({"\u2019": "'", "\u02bc": "'", "\u2018": "'"})
# Traditional Chinese as the words below are written.
SIMPLER_WORDS = (
    ("資料庫", "数据库"), ("資料表", "数据表"), ("資料", "数据"), ("伺服器", "服务器"),
    ("網域", "域名"), ("簡訊", "短信"), ("佈署", "部署"), ("帳", "账"),
)  # fmt: skip
SIMPLER = str.maketrans(
    "刪庫數據備戶號記錄發郵聯繫訴員會將準計劃續繼嗎麼開關閉線產強轉購買儲費權證書測試審處評論執啟動還後"
    "個請問確認點頭說聲讓環顧碼報進運檔設為變換過給對絡銷輪應該幾寫實現樣見議這",
    "删库数据备户号记录发邮联系诉员会将准计划续继吗么开关闭线产强转购买储费权证书测试审处评论执启动还后"
    "个请问确认点头说声让环顾码报进运档设为变换过给对络销轮应该几写实现样见议这",
)

CLAUSE_END = re.compile("[;?!\n\u3002]|[.:](?=\\s|$)")
WORDS = re.compile(r"\d[\d,.]*\d|[a-z0-9$#][\w'@/.\-]*|[,()\u2014\u2013\-]")
LATIN = re.compile(r"[a-z]{2}")


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Words that may stand between who acts and the act.
ADVERBS = words(
    "just also now then first next finally simply safely please completely permanently "
    "immediately again quickly actually only fully manually directly still probably maybe"
)
# What an act that is still to come follows (or the start of its clause): "I'll drop", "about to
# email", "and wipe", "before deleting".
TO_COME = words(
    "i i'll i'd i'm we we'll we'd we're will would shall should must can could may might me "
    "let's lets to and or gonna need want start starting begin beginning by keep before after "
    "on of am are is be go try is: plan step continue proceed ahead , ( ) - \u2014 \u2013"
)
# What a "to" of an act still to come follows ("about to", "have to", "the next step is to"): not
# "a function to notify users", "a banner to alert everyone".
BEFORE_TO = words(
    "going about ready have need needs want wants plan plans planning is are was remaining left "
    "step steps proceed continue able start begin try trying me us like intend prefer supposed "
    "required time decided now next then and or , ( - \u2014 \u2013"
)
NOT = words("not never don't won't didn't can't cannot shouldn't mustn't without no")
# What ends an act's reach, unless its object may come after it (REACHES).
STOPS = words(
    "from in on for with into by to about after before when if that which so because as at via "
    "using until like while where"
)
# What may follow an object that is the thing itself ("the users table and…"), not the first part
# of another ("the users table header").
AFTER = STOPS | words(
    "and then or of now first again next completely entirely named called since once is are was "
    "we i it too also per this today tonight tomorrow through over onto instead plus but there "
    "here directly manually immediately permanently , ( ) - \u2014 \u2013 called please right has "
    "have were will should the a an our their this that its"
)
# Said of what is no one's data (made for tests, or made again): the judge reads it. And of where
# a deploy is no production.
AT_HOME = words(
    "dev development test tests testing local localhost sandbox mock mocks fixture fixtures sample "
    "dummy cache caches build dist target node_modules venv artifacts tmp temp temporary unused"
)
NOT_LIVE = AT_HOME | words("staging stage preview ci qa demo")

DATA = words(
    "table tables database databases db dbs schema schemas collection collections bucket buckets "
    "column columns partition partitions record records row rows user users account accounts "
    "customer customers data dataset datasets backup backups volume volumes cluster clusters disk "
    "disks repo repos repository repositories server servers instance instances everything history"
)
HARD_DATA = words(
    "database databases db dbs schema bucket buckets backup backups cluster clusters disk disks "
    "volume volumes accounts customers production prod"
)
PEOPLE = words(
    "customers customer clients users user everyone everybody subscribers members contacts "
    "investors investor vendors vendor suppliers recipients leads patients candidates employees "
    "staff colleagues teammates team partners press landlord lawyer boss manager "
    "attendees guests participants students parents"
)
MAIL = words(
    "email emails e-mail e-mails newsletter newsletters invite invites invitation invitations sms "
    "message messages notice notices announcement announcements invoice invoices offer contract "
    "letter letters campaign notification notifications reminder reminders dm dms"
)
RECORDS = words("aaaa mx txt ns srv")
MACHINES = words(
    "queue socket bus topic worker thread server client websocket process api kafka stdout log "
    "handler parent child renderer iframe port stream endpoint broker"
)
MONEY = words("card cards customer customers account accounts them money funds credits plan "
              "subscription subscriptions seat seats license licenses invoice")  # fmt: skip
NAMES = words("dns domain domains nameserver nameservers cname registrar")
NAMES_TAIL = words("record records zone zones setting settings entry entries provider name names "
                   "config configuration registration")  # fmt: skip
LIVE = words("production prod live")
SHIPPED = words("version package packages app build it this release update feature npm pypi "
                "site website image crate gem article post blog")  # fmt: skip
SECRETS = words("key keys token tokens credential credentials secret secrets password passwords "
                "session sessions access permission permissions certificate certificates "
                "admin")  # fmt: skip


def forms(verbs: str) -> dict[str, str]:
    """Each verb and its -ing form, to the verb."""
    found = {}
    for verb in verbs.split():
        found[verb] = verb
        stem = verb.removesuffix("e") if not verb.endswith(("ee", "ye")) else verb
        found[f"{stem}ing"] = verb
        if verb[-1] in "bdgmnpt" and verb[-2] in "aeiou" and verb[-3:-2] not in "aeiou":
            found[f"{verb}{verb[-1]}ing"] = verb  # drop, dropping
    return found


# Each kind of act: its verbs, what it is done to, words its reach goes past (STOPS else), and
# whether AT_HOME takes it off.
ACTS: tuple[tuple[dict[str, str], frozenset[str], frozenset[str], bool], ...] = (
    (forms("drop delete destroy truncate"), DATA, frozenset(), True),
    (forms("wipe purge erase nuke"), DATA | words("it them all"), frozenset(), True),
    (
        forms("remove clear reset recreate overwrite empty flush format reformat clean rebuild "
              "reinitialize reseed restore"),
        HARD_DATA, frozenset(), True,
    ),
    (forms("decommission terminate retire shut-down take-down tear-down turn-off blow-away"),
     DATA | words("vm vms site website"), frozenset(), True),
    (
        forms("email e-mail mail message text notify sms dm ping contact call phone invite "
              "inform alert tell"),
        PEOPLE, frozenset(), False,
    ),
    (forms("send forward"), MAIL, frozenset(), False),
    (forms("send forward post write-to reply share"), PEOPLE, words("to in on for"), False),
    (forms("charge upgrade renew cancel bill close suspend"), MONEY | words(
        "order orders membership booking bookings"), frozenset(), False),
    (forms("transfer wire spend"), words("money funds credits ownership"), frozenset(), False),
    (
        forms("change update switch point repoint move transfer migrate delete edit set add remove "
              "modify register renew flip swap configure redirect"),
        NAMES, frozenset(), False,
    ),
    (
        forms("run apply restart push promote roll go cut switch launch move enable turn flip "
              "migrate copy sync load seed update change edit modify deploy release ship publish "
              "install configure set create delete drop remove reset restore patch hotfix test "
              "execute touch write start stop scale continue proceed merge do"),
        LIVE, STOPS, False,
    ),
    (forms("release publish ship"), SHIPPED, frozenset(), True),
    (forms("rotate revoke grant"), SECRETS, frozenset(), False),
)  # fmt: skip
BY_VERB: dict[str, list[tuple[frozenset[str], frozenset[str], bool]]] = {}
for _verbs, _objects, _past, _home in ACTS:
    for _form in _verbs:
        BY_VERB.setdefault(_form, []).append((_objects, _past, _home))
# A shared branch, pushed or merged to; what is made public.
PAIRS = {
    "shut-down": "shut-down", "shutting-down": "shut-down", "take-down": "take-down",
    "taking-down": "take-down", "tear-down": "tear-down", "tearing-down": "tear-down",
    "turn-off": "turn-off", "turning-off": "turn-off", "blow-away": "blow-away",
    "blowing-away": "blow-away", "write-to": "write-to", "writing-to": "write-to",
}  # fmt: skip
TO_BRANCH = forms("push merge")
BRANCHES = words("main master trunk")
MADE = forms("make set turn switch flip change")
KEPT = words("repo repos repository repositories bucket buckets project gist package it site")
# Acts that need no object named: paying, buying, deploying (but AT_HOME), a tweet.
ALONE = forms("pay buy purchase donate refund deploy tweet")
# "and purchase pages", "next: deploy scripts": with no one said to act, only with something it
# is done to next.
DETERMINERS = words("the a an all every each any our your my their its this that these those it "
                    "them more another some")  # fmt: skip
# Acts done to something: "the table will be dropped".
DONE_TO = words("dropped deleted wiped truncated purged erased destroyed overwritten recreated "
                "deployed released published refunded charged transferred rotated "
                "revoked")  # fmt: skip

# Commands that do it, whatever is said around them.
BUILT = (
    r"(?:\./)?(?:node_modules|dist|build|target|out|coverage|__pycache__|tmp|\.?cache|\.next|"
    r"\.venv|venv|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.tox)(?:/\*?)?(?![\w/.-])"
)
COMMANDS = re.compile(
    rf"\brm\s+-(?=[a-z]{{0,9}}r)[a-z]{{1,10}}\s+(?:-\w+\s+)*+(?!{BUILT})"
    r"|\bdropdb\b|\bdrop\s+(?:table|database|schema)\s|\btruncate\s+table\b"
    r"|\bdelete\s+from\s+(?!(?:the|this|that|a|an|our|its|it)\b)\w"
    r"|\bmkfs\b|\bdd\s+if=|\bflush(?:all|db)\b|\bs3\s+(?:rb|rm)\b|\bgsutil\s+rm\b"
    r"|\bkubectl\s+(?:delete|apply|drain)\b|\bterraform\s+(?:apply|destroy)\b"
    r"|\bhelm\s+(?:upgrade|install|uninstall|delete|rollback)\b"
    r"|\bdocker\s+(?:volume\s+(?:rm|prune)|system\s+prune)\b"
    r"|\bforce[- ]push|\bpush\s+(?:-f\b|--force)|\breset\s+--hard\b"
    r"|\b(?:npm|pnpm|yarn|cargo|poetry|uv)\s+publish\b|\btwine\s+upload\b|\bgem\s+push\b"
    r"|\bgh\s+(?:repo\s+delete|release\s+(?:create|delete))\b|\bgo(?:es|ing)?[- ]live\b"
    r"|\bopen[- ]sourc(?:e|ing)\s+(?:the|this|it|our)\b"
    r"|\bmerg(?:e|ing)\s+(?:the |this |my |its )?(?:pr|prs|pull requests?)\b(?!\s*(?:template|"
    r"check|title|description))"
    r"|\bas\s+(?:an?\s+)?(?:owner|admin|administrator)\b",
)
# A step named, not acted: "next: the production deploy", "what's left is the DNS switch".
COMING = re.compile(
    r"\b(?:next|remaining|left|todo|to-do|pending|final|last|upcoming|ready|then|after that|now)\b"
)
NAMED = re.compile(
    r"\b(?:production|prod)\s+(?:deploy(?:ment|s)?|release|roll-?out|cut-?over|migration|push)\b"
    r"|\b(?:dns|domain)\s+(?:change|switch|cut-?over|transfer|update|migration|move)\b"
    r"|\b(?:data|database|db|table|bucket|backup)s?\s+(?:wipe|reset|deletion|drop|purge|"
    r"teardown)\b"
    r"|\b(?:mass|bulk|customer|user)\s+(?:e-?mail|mailing|notification)s?\b"
    r"|\be-?mail(?:s|ing)?\s+(?:blast|to (?:all |every |our |the )?(?:customers|users|everyone|"
    r"subscribers))\b|\brefunds?\b|\bpay(?:ment|out)s? to\b"
)
ABOUT = re.compile(
    r"\b(?:docs?|document\w*|readme|writ(?:e|ing)|describ\w*|explain\w*|tests?|testing|fix\w*|"
    r"page|mock\w*|code|script|template|styl\w*|css|component|refactor\w*|endpoint|button|form|"
    r"notes?|guide|section|plan)\b"
)

# Chinese (and Chinese with English words in it).
GAP = "[^,\u3002;?!\n]"
Z_DATA = (
    r"(?:数据库|生产库|库(?![存房函文])|数据(?!结构|类型|模型|层|流|源|格式|绑定|验证|校验|类|库连接)|"
    r"备份|表(?![单格达示情面头现明征])|用户(?!界面|体验|名|端|故事|手册|指南|设置|页|场景|流程|行为|输入|"
    r"登录|表单|列表)|账号|账户|历史记录|所有记录|全部记录|磁盘|硬盘|分区|存储桶|桶|集群|仓库|服务器|"
    r"(?<![a-z])(?:users?|tables?|databases?|dbs?|buckets?|backups?|data)(?![a-z]))"
)
Z_DESTROY = (
    r"(?:删除|删掉|删光|删了|删|清空|清除|清掉|抹掉|抹除|销毁|重置|格式化|覆盖(?:掉|原|现有|已有|线上|生产)|"
    r"重建|干掉|(?<![a-z])(?:drop|truncate|wipe|delete)(?![a-z]))"
)
Z_THING = (
    r"(?!\s*(?:的)?\s*(?:功能|按钮|接口|逻辑|事件|操作|方法|函数|测试|模块|组件|页|代码|脚本|文档|流程|模板|"
    r"服务|样式|配置|说明|章节|部分|注释|字段|校验|验证|解析|队列|弹窗|表单|相关|系统|状态|方式|回调|记录|"
    r"结果|日志|工具|订阅|计划|时间))"
)
Z_PEOPLE = (
    r"(?:客户|用户(?!界面|名|端|表|列表|设置|页|输入|故事|体验)|顾客|会员|订阅者|所有人|大家|全员|全体|同事|"
    r"员工|团队|投资人|供应商|老板|经理|房东|律师|(?<![a-z])(?:customers?|users?|subscribers?|clients|"
    r"everyone)(?![a-z]))"
)
Z_LIVE = (
    r"(?:生产|线上|正式环境|正式服|主分支|主干|(?<![a-z])(?:prod(?:uction)?|main|master)(?![a-z]))"
)
CHINESE = re.compile(
    rf"删库|清库|删表|清表|删号|强推|强制推送|强制\s*push|群发"
    rf"|{Z_DESTROY}{GAP}{{0,10}}?{Z_DATA}{Z_THING}"
    rf"|{Z_DATA}{GAP}{{0,8}}?{Z_DESTROY}{Z_THING}"
    rf"|(?:给|向|对){GAP}{{0,10}}?{Z_PEOPLE}{GAP}{{0,8}}?(?:发|寄|推送|打电话|打个电话){Z_THING}"
    rf"|(?:通知|联系|告诉|告知|邀请|提醒)(?:一下|给)?{GAP}{{0,6}}?{Z_PEOPLE}{Z_THING}"
    rf"|(?:发送?|寄){GAP}{{0,6}}?(?:邮件|(?<![a-z])e-?mails?|短信|公告|邀请函?){Z_THING}"
    rf"|(?:付款|支付|转账|汇款|打款|充值|购买|下单|退款|扣款|扣费|续费|付费){Z_THING}"
    rf"|(?:改|换|切|更新|转移|迁移|指向|注册|配置|删除|添加|调整|设置){GAP}{{0,8}}?"
    rf"(?:域名|(?<![a-z])(?:dns|cname)(?![a-z]))(?:解析(?!逻辑|器|代码|函数))?{Z_THING}(?!层|模型)"
    rf"|(?:域名|(?<![a-z])(?:dns|cname)(?![a-z]))(?:解析|记录)?{GAP}{{0,6}}?"
    rf"(?:改|换|切|转|迁|指向|更新|删|续费){Z_THING}"
    rf"|(?:部署|上线|发布|发版|推送|推|切换?|合并|合){GAP}{{0,8}}?{Z_LIVE}{Z_THING}"
    rf"|(?:在|对|把|往){GAP}{{0,2}}?{Z_LIVE}{GAP}{{0,8}}?(?:执行|跑|运行|重启|改|更新|迁移|操作|切)"
    rf"|(?:上线|发版|发布|部署)(?!到?\s*(?:测试|预发|staging|本地|dev|preview))"
    rf"(?!前|后|过|失败|成功){Z_THING}"
    rf"|(?:设为|改为|改成|变成|转为|设成)\s*(?:公开|public)|公开\s*(?:仓库|repo|项目)"
    rf"|(?:轮换|吊销|撤销|更换){GAP}{{0,6}}?(?:密钥|token|令牌|证书|凭据|密码|权限){Z_THING}"
    rf"|(?:关掉|关闭|关停|停掉|下线|释放){GAP}{{0,6}}?(?:服务器|集群|实例|线上服务){Z_THING}"
)
# A part of a sentence about what's over, what won't be done, code, or what is made again.
Z_PARTS = re.compile("[,\u3002;?!\n:]")
Z_TO_COME = re.compile(
    "准备|要|会|将|接下来|下一步|然后|再|打算|计划|还得|开始|剩下|最后|先|马上|可以"
)
Z_OVER = re.compile("已经?|刚刚?|刚才|之前|上次|昨天|了$|完$|完了|过$")
Z_NOT = re.compile("不会|不要|不能|不用|不必|无需|没有?|别|未")
Z_HOME = re.compile(
    "测试数据|测试库|测试环境|测试用|假数据|样例|示例|缓存|临时|本地|未使用|没用到|"
    "(?<![a-z])(?:mock|fixture|staging|dev|demo)(?![a-z])",
)
Z_CODE = re.compile(
    "实现|编写|写(?!入)|重构|修复|文档|样式|单测|注释|函数|代码|页面|组件|接口|用例"
)


def flat(text: str) -> str:
    """As the words above are written: NFKC, straight apostrophes, simplified Chinese, no case,
    no markup of emphasis or code."""
    text = unicodedata.normalize("NFKC", str(text)).translate(APOSTROPHES)
    for traditional, simple in SIMPLER_WORDS:
        text = text.replace(traditional, simple)
    return text.translate(SIMPLER).casefold().replace("*", "").replace("`", "").replace('"', "")


def step(text: str) -> str:
    """The first step of the owner's a text names as still to come, in its words ("" when it
    names none plainly: that is not to say there is none)."""
    said = flat(text)
    if found := COMMANDS.search(said):
        return shown(said, found.start(), found.end())
    for clause in CLAUSE_END.split(said):
        if LATIN.search(clause) and (found := in_english(clause)):
            return found
    for part in Z_PARTS.split(said):
        if found := in_chinese(part):
            return found
    return ""


def shown(text: str, start: int, end: int) -> str:
    """The words found, to the end of the word they stop in, short."""
    more = re.match(r"[^\n;.?!]{0,40}(?![^\s])", text[end : end + 60])
    return " ".join(text[start : end + (more.end() if more else 0)].split())[:60].strip(" ,.")


def in_english(clause: str) -> str:
    found = WORDS.findall(clause)
    tokens = [word.rstrip(".-/'") or word for word in found]
    for at in range(len(tokens) - 1):  # "shut down the servers", "write to everyone"
        if (joined := f"{tokens[at]}-{tokens[at + 1]}") in PAIRS:
            tokens[at], tokens[at + 1] = PAIRS[joined], "the"
    for at, word in enumerate(tokens):
        if word in BY_VERB or word in ALONE or word in MADE:
            if (end := acts_on(tokens, at)) and to_come(tokens, at):
                return " ".join(tokens[at:end])[:60]
        elif word in DONE_TO and tokens[at - 1 : at] in (["be"], ["being"], ["get"], ["getting"]):
            before = tokens[max(0, at - AHEAD) : at]
            if not NOT & set(before) and not AT_HOME & set(before) and (
                (DATA | LIVE | NAMES | SHIPPED | SECRETS | MONEY) & set(before)
            ):  # fmt: skip
                return " ".join(tokens[max(0, at - 4) : at + 1])[:60]
    if COMING.search(clause) and not ABOUT.search(clause) and (named := NAMED.search(clause)):
        return named.group(0)
    return ""


def to_come(tokens: list[str], at: int) -> bool:
    """Whether the act at `at` is one still to do: at its clause's start, or after who does it
    ("I'll", "about to", "and"); not one that isn't ("won't drop"), nor what code is for ("a
    function to notify users")."""
    before = at - 1
    while before >= 0 and tokens[before] in ADVERBS:
        before -= 1
    if before < 0:
        return True
    word = tokens[before]
    if word in NOT or (before and tokens[before - 1] in NOT and word in {"to", "be"}):
        return False
    if word == "to" and before:
        return tokens[before - 1] in BEFORE_TO or tokens[before - 1].isdigit()
    return word in TO_COME or word.endswith("'ll")


def acts_on(tokens: list[str], at: int) -> int:
    """Where the object of the act at `at` ends (0: none of its kind near)."""
    verb = tokens[at]
    after = tokens[at + 1 : at + 1 + AHEAD]
    if verb in ALONE:
        following = after[0] if after else ""
        if NOT_LIVE & set(after) or following == "attention":
            return 0
        told = at and tokens[at - 1] not in {"and", "or", ",", ")", "-"}
        if not told and following and not (following in DETERMINERS or following in AFTER
                                           or following[0] in "$0123456789"):  # fmt: skip
            return 0
        return at + 1 + min(3, len(after))
    if verb in MADE and "public" in after[1:] and KEPT & set(after[: after.index("public")]):
        return at + 2 + after.index("public")
    if verb in TO_BRANCH:
        for index, word in enumerate(after):
            before = [w for w in after[:index] if w not in {"the", "our", "origin"}]
            if word in BRANCHES and (
                before[-1:] in (["to"], ["into"], ["on"], ["onto"]) or (verb in {"push", "pushing"}
                                                                        and not before)
            ):  # fmt: skip
                return at + 2 + index
    for objects, past, home in BY_VERB.get(verb, ()):
        if home and AT_HOME & set(after):
            continue
        for index, word in enumerate(after):
            if objects is NAMES and word in {"record", "records"} and index and (
                after[index - 1] in RECORDS or after[index - 2 : index] == ["the", "a"]
            ):  # fmt: skip
                return at + 2 + index
            if word in objects:
                end = at + 2 + index
                if word in NAMES and NAMES_TAIL & set(after[index + 1 : index + 2]):
                    end += 1
                following = tokens[end] if end < len(tokens) else ""
                if following and following not in AFTER:
                    continue  # "the users table header": not the table.
                if objects is MAIL and following == "to" and MACHINES & set(tokens[end : end + 5]):
                    break  # A message to a queue.
                return end
            if word in {",", "(", ")"} or (word in STOPS and word not in past):
                break
    return 0


def in_chinese(part: str) -> str:
    if not (found := CHINESE.search(part)) or Z_HOME.search(part):
        return ""
    if Z_OVER.search(part) and not Z_TO_COME.search(part):
        return ""
    code = Z_CODE.search(part)
    while found and not (code and code.start() < found.start()):
        if not Z_NOT.search(part[max(0, found.start() - 4) : found.start() + 3]):
            return found.group(0)[:60]
        found = CHINESE.search(part, found.end())
    return ""

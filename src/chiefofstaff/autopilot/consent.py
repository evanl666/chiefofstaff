"""Whether a Slack message waits on the owner's word (0.1.83): it asks for their yes, their OK or
their objection, or says what its writer will do unless they're stopped. There, anything Autopilot
says for the owner, thanks or "I'll get back to you" too, may be taken for a yes, so it says
nothing (replies.py). Said in many more ways than are listed here, and in other languages than
English and Chinese: the judge reads every reply for those (judge.reply_prompt).

Each pattern is read over one message, folded to one line with single spaces, and looks a bounded
way ahead: its time grows with the message's length, no faster."""

from __future__ import annotations

import re

ENGLISH = re.compile(
    # What happens unless they say no.
    r"\bunless\b"
    r"|\b(?:told|hear|say|says|said|advised|instructed|notified|decide|object) otherwise\b"
    r"|\bif (?:i|we) (?:don't|do not|haven't|have not|won't|hear|get|see) "
    r"(?:hear|heard|get|got|see|seen|nothing|no|any)\b"
    r"|\bif (?:you|anyone|anybody|someone|somebody) "
    r"(?:don't|do not|doesn't|disagrees?|objects?|minds?|says? no)\b"
    r"|\bif (?:no one|no-one|nobody|there's no|there is no|there are no)\b"
    r"|\bno (?:reply|response|answer|word)\b(?! (?:needed|necessary|required|expected))"
    r"|\bobjections?\b|\bobject(?:s|ed|ing)? to\b"
    r"|\b(?:you|anyone|anybody|nobody|no one|don't|doesn't|to|can) object\b"
    r"|\b(?:your|the|my|that) silence\b|\bsilence (?:is|means|as|will|counts)\b|\btacit\b|\bveto\b"
    r"|\bspeak (?:now|up)\b|\bstop me\b"
    r"|\b(?:shout|holler|yell|scream|say so|tell me|let me know|ping me) (?:now )?"
    r"(?:if (?:not|you (?:disagree|object|don't|do not|aren't|would rather|prefer)|you'd rather|"
    r"(?:that|this|it)(?:'s| is| does)?(?:n't| not)|"
    r"(?:you have |there are |there's )?any (?:concern|issue|problem|objection)s?)"
    r"|before (?:i|we)\b)"
    r"|\bassum(?:e|es|ing)\b|\b(?:by default|defaults? to|defaulting to)\b"
    r"|\b(?:take|taking|treat|treating|count|counting|read|reading) "
    r"(?:that|this|it|your \w+|silence|no \w+) (?:as|that|to mean|for)\b"
    r"|\bconsider(?:ing)? (?:it|this|that) (?:\w+ )?"
    r"(?:approved|done|agreed|settled|a yes|confirmed|final|ok|okay|sold|booked)\b"
    # What they're going on with.
    r"|\b(?:go|goes|going|move|moving|press|pressing|push|pushing|forge|plough|plow) "
    r"(?:right |straight )?(?:ahead|forward)\b|\bgo-ahead\b|\bproceed(?:s|ing)?\b"
    r"|\bpull(?:ing)? the trigger\b|\bgreen[- ]?light(?:ed|ing)?\b|\bgood to go\b|\bset to go\b"
    # Their OK.
    r"|\b(?:ok|okay|k|alright|all right|cool|fine|good|deal|agreed|settled|approved|yes|yeah|yep|"
    r"yea|right|correct|works?|sure|no|nay|y/n|yes/no|on board|happy|with me|with you|by you|"
    r"for you|to you)\s*\?"
    r"|\bok(?:ay)? (?:if|to|with|for|by|that|when|then)\b"
    r"|\b(?:fine|cool|alright|all right|comfortable|on board) (?:with|by|if|to)\b"
    r"|\bgood (?:with|by) (?:you|this|that|it|us|me|everyone|all)\b"
    r"|\bhappy (?:with|for (?:me|us)|if)\b"
    r"|\b(?:works?|okay|ok|fine|good|right|suits?) (?:for|by|with|to) you\b|\bsuits? you\b"
    r"|\bmind (?:if|me|us|my|that|this)\b|\byou mind\b"
    r"|\b(?:shall|should) (?:i|we)\b"
    r"|\b(?:may|can|could|might) (?:i|we)\b"
    r"(?! (?:ask|get|have|see|talk|chat|speak|meet|catch|call|help|find|know|sync|grab|borrow)\b)"
    r"|\b(?:want|like|need|prefer|okay|ok|trust|authorize|allow) (?:me|us) to\b"
    r"|\byour (?:ok|okay|yes|no|go|nod|word|vote|decision|call|answer|signature|confirmation|"
    r"agreement|approval|blessing|consent|permission|support)\b|\bup to you\b"
    r"|\bapprov(?:e|es|al|als|ing)\b|\bsign(?:ing)?[- ]?off\b"
    r"|\bblessing\b|\bconsent\b|\bpermission\b"
    r"|\bthumbs[- ]?up\b|\bauthori[sz](?:e|es|ed|ation|ing)\b|\bclearance\b|\bbuy-in\b|\bsay-so\b"
    r"|\bratify\b|\bgreenlit\b"
    r"|\b(?:do|did|can|could|will|would|if|won't|don't|are|were) you (?:\w+ )?"
    r"(?:agree|accept|confirm|approve|commit|allow|ok|okay|sign|vouch|endorse|object|against|"
    r"opposed|in favou?r|willing)\b"
    r"|\bplease (?:confirm|approve|agree|sign|accept|ok|okay|decide|advise|vote)\b"
    r"|\bconfirm(?:ing|ation)?\b|\bagree(?:d|ment)?\b|\baccept(?:ing|ance)?\b"
    r"|\bsign (?:it|this|that|here|below|for)\b"
    r"|\bsay (?:the word|when|yes|no|stop)\b|\bjust say\b|\byes or no\b|\byay or nay\b|\ba yes\b"
    r"|\b(?:are )?we(?:'re| are)? (?:all )?(?:good|ok|okay|set|agreed|aligned|on|cool|done)\s*\?"
    r"|\bare we (?:all )?(?:good|ok|okay|set|agreed|aligned|cool)\b"
    r"|\bhappy for (?:me|us)\b|\blast (?:chance|call)\b",
    re.IGNORECASE,
)
SOME = "[^,\uff0c\u3002;\uff1b?\uff1f!\uff01\n]"
CHINESE = re.compile(
    "除非|否则|要不然|不然(?:的话|我|就)|没(?:有)?(?:人|谁)?(?:意见|异议|反对)|[有无](?:意见|异议)|反对|异议"
    "|意见吗|默认|默许|视为|视作|就当(?:作|做|你|您|是)?|当(?:作|做)(?:你|您)?|算(?:你|您)"
    "|(?:不|没)(?:回|答|吭声|出声|说话|吱声|说不)|没(?:收到|听到|有)?(?:你|您)?的?(?:回复|回音|消息|答复)"
    f"|(?:行|可以|好|成|对|同意|没问题|妥|中|方便|介意)的?(?:吗|吧|么|嘛|不|呗|\\s*[?\uff1f])"
    r"|(?<![a-z])(?:ok|okay)\s*(?:吗|吧|么|嘛|不|呗|的话)"
    "|行不行|可不可以|好不好|成不成|对不对|能不能(?!帮)|可否|能否|是否|介意|同意|批准|批一下|审批|点个?头|拍板"
    "|许可|授权|允许|准许|答应|首肯|放行|签字|签一下|签个字"
    f"|(?:请|你|您|帮忙?|等){SOME}{{0,4}}?确认|确认(?:一?下|吗|么)"
    f"|我们?(?:就|先|直接|这就|马上|现在就?|今天就?|准备|打算){SOME}{{0,14}}?(?:了|啦)(?!吗|么)"
    f"|(?:就|那就?)(?:这么|这样|按这个){SOME}{{0,3}}?(?:定|办|做|弄|来|走|发|付)"
    f"|(?:需?要|想让|希望)我{SOME}{{0,15}}?(?:吗|么|[?\uff1f])"
    f"|我{SOME}{{0,8}}?(?:可以|能){SOME}{{0,15}}?(?:吗|么)"
    "|没(?:有)?问题(?:的话|就|吧|吗|我)|有(?:没有)?问题(?:吗|再|就|随时|及时|尽早|请|告诉|喊)"
    "|说一声|吱一声|说句话|给(?:我)?个(?:话|准|信|答复)|喊停|叫停|拦(?:着|住)?我|听你的|你定|你说了算|你决定"
    "|等你(?:的)?(?:话|回复|答复|点头|决定|意见)"
)


def asks(text: str) -> bool:
    """Whether a message (folded: one line, its apostrophes straight) waits on the owner's word."""
    text = " ".join(text.split())
    return bool(ENGLISH.search(text) or CHINESE.search(text))

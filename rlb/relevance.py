"""Shared topic and reply checks. Search terms alone are never evidence."""
from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Topic:
    action: str  # post, question, complaint, skip
    reason: str
    product: str = ""
    needs_body: bool = False


def normalize(text):
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[\s\u200b-\u200f\ufeff]+", "", value)


_DISK = re.compile(r"网盘|云盘|夸克|百度盘|阿里盘|迅雷盘|uc盘|123盘")
_AI = re.compile(r"(?<![a-z])ai(?![a-z])|人工智能|豆包|千问|通义|deepseek|chatgpt|gemini|kimi|元宝|即梦|可灵")
_TOOL = re.compile(r"工具|软件|应用|分享变现|助手|效率|写作|绘画|办公|生成|工作台|作图|修图|剪辑|海报|建模|插件|教程|实操|实测|使用|怎么用|入门|教学|操作|保姆级|用法|功能|技巧|推荐|测评|指南|体验|演示|攻略|分享|合集")
_BUSINESS = re.compile(
    r"拉新(?![郎娘车])|地推(?:项目|接单|推广|团队|渠道)|网推项目|推广(?:项目|渠道|佣金|返佣|赚钱|变现|接单|平台|结算|分成)|"
    r"(?:网盘|云盘|夸克|ai工具|app|软件|应用|豆包|千问|短剧|小说)推广|"
    r"渠道返佣|邀请新用户|注册返佣|转存收益|转存佣金|cpa(?:推广|项目|渠道)"
)
_NEGATIVE = re.compile(r"拒绝(?:任何)?推广|禁止推广|不接推广|非推广|不是拉新|不做拉新|无关拉新|与拉新无关|禁止广告|勿打广告")
_TEAM = re.compile(r"团队|工作室|带人|带队|招代理|渠道代理|项目代理|拉新代理|代理拉新|地推代理|推广代理|招募代理|(?:一级|二级|区域|城市)代理")
_MULTI = re.compile(
    r"多人(?:协作|配合|执行|操作|一起|同时|团队|分工|对账|管理|跑|参与|分配|推广|拉新)|"
    r"(?:团队|工作室|组员|队员|代理|带队|带了|带着|带领|带人|共有|共计|现有|我们|合伙).{0,8}"
    r"(?<!\d)(?:[2-9]|[1-9]\d+|[两二三四五六七八九十几数百千多]+)(?:个|名|多|余)?(?:人|伙伴|组员|队员|代理|成员|学员|同事)|"
    r"(?<!\d)(?:[2-9]|[1-9]\d+|[两二三四五六七八九十几数百千多]+)(?:个|名|多|余)?(?:人|伙伴|组员|队员|代理|成员|学员|同事)"
    r"(?:的|小|一起|组成的|组成|负责|分别|分组|同时|一起做|合伙|协同|一起跑)?(?:团队|工作室|协作|分工|推广|拉新|地推|跑单|组队|对账|接单)|"
    r"(?:批量|成批)(?:执行|操作|分发|提交|接单|跑单|出单|推广|拉新|核对|对账|回填|管理|派单)|"
    r"(?:每天|每日|一天|日均|日结|单日|每月|月均|月结|累计|共计|完成|提交|有效|跑了|出了|出单|日出|日跑|日接|总计)"
    r"(?:出单|跑单|跑|出|做|有|完成|提交|超过|近|约|了|共|达|有效|:|为|可达|可做|接|做了){0,3}"
    r"(?:[2-9]|[1-9]\d+|[两二三四五六七八九十几数百千万]+)(?:多|余|\+|万|千)?(?:单|条(?:数据|记录)|笔)"
)
_INCIDENT = re.compile(r"扣量|扣单|少结|不结算|不打款|不给结|没结算|未结算|结不了|结算不了|拖欠|拖款|拖结算|跑路|卷款|赖账|不回款|不发佣金|(?:收益|返佣|佣金|款项|结算).{0,5}(?:不到账|没到|未到|被扣|被拖|不给|拖延|不发|少了|少算)")
_NO_INCIDENT = re.compile(r"不扣量|没扣量|没有扣量|不会扣量|不跑路|没跑路|没有跑路|不会跑路|杜绝扣量")
_OFF_TOPIC = re.compile(r"游戏引擎|函数调用|代码评测|代理服务器|网络代理|反向代理|藏品结算|赛季结算|游戏结算|虚拟卡横评")
_INTENT = (
    r"推广|拉新|返佣|变现|佣金|分销|地推接单|渠道分成|邀请奖励|转存收益|赚取收益|推广收益|"
    r"(?:这个|这种|工具|软件|网盘|分享资源|分享链接|推荐好友|邀请好友|转存).{0,5}赚钱"
)
_QUESTION = re.compile(
    rf"(?:如何|怎么|怎样|咋|哪里|哪儿|在哪|哪[个种家些]|能否|能不能|可不可以|有没有|有无|请教|求教|求个|^求|求推荐|想了解).{{0,12}}(?:{_INTENT})|"
    rf"(?:{_INTENT}).{{0,12}}(?:如何|怎么|怎样|咋|去哪|哪里|哪儿|在哪|哪[个种家些]|什么|多少|有无|有没有|能否|可否|吗|么$|[?])|"
    rf"(?:请问|想问|问下|谁知道).{{0,12}}(?:{_INTENT}).{{0,6}}(?:渠道|入口|平台|方法|流程|条件|途径|项目|价格|方式)|"
    rf"(?:可以|能|有|支持|开放).{{0,6}}(?:{_INTENT})(?:吗|么|不|[?])"
)
_NO_INTENT = re.compile(
    r"(?:别|不要|禁止|拒绝|不想|不做|不用|不需要|不是|不搞|不接|无需|不考虑|不支持|不让|不问|不求|不谈|不涉及|别再|勿|不感兴趣)"
    r"(?:做|搞|发|看|聊)?(?:推广|拉新|变现|返佣|广告)|"
    r"广告|恰饭|私信我|加我|找我|联系我|看我主页|主页有|带你|加群|招代理|我来教|教你|教程在|教程见|"
    r"推广(?:自己|我的|一下|视频|作品|账号|课程|店铺|产品|歌曲|游戏|小说|抖音|微信|公司|品牌|位)|"
    r"推广码怎么填|推广链接怎么打开|关闭推广|取消推广|屏蔽推广|又是推广|是不是.{0,4}推广|这是.{0,4}推广|接推广了|"
    r"怎么又是|推广链接怎么用|推广码怎么用|推广链接怎么点|推广怎么关|推广怎么屏蔽|推广怎么取消|推广怎么去掉|推广是什么意思|推广是什么东西|视频是推广|这是个推广|是推广吗|是推广么|是推广[?]|推广吧|推广勿扰|广告勿扰|不要再推|怎么又推广|为何推广|多少钱一条|付费推广|商业推广|推广视频|视频推广|推广太多|全是推广|为啥推广|为什么推广|反感推广|别推了|拒绝营销|推广链接打不开"
)
_USAGE = re.compile(
    r"怎么下载|如何下载|怎么安装|怎么注册|打不开|在哪下载|怎么关闭|怎么取消|怎么屏蔽|怎么举报|"
    r"怎么去掉|怎么填|怎么删除|怎么领取|怎么看推广|推广码在哪填|推广链接在哪填|怎么跳过|求下载|求安装"
)
_COMPLAINT = re.compile(r"扣量|扣单|不结算|没结算|未结算|不给结|不打款|不回款|不发佣金|少结|拖欠|赖账|跑路|卷款|白干|少数据|没数据|结算不了|佣金不到账|佣金没到|提现不了")
_NO_COMPLAINT = re.compile(r"不扣量|没有扣量|没遇到|没碰到|没被坑|没被扣|不会不结算|避免扣量|防止扣量|谨防|小心|警惕|如果|假如|一旦|可能|没遇到|并没有|从来没有|没有跑路|并未|不跑路|没跑路|没扣量|不会扣量|从未扣量|防扣量|没被骗|没有被骗|防止跑路|不会跑路|正常结算|按时结算|怎么防|如何防|会不会|是否|有没有|[?吗]")


def channel_profile(titles, keywords):
    """Match a single authored work. Unrelated titles must not form a combined hit."""
    terms = [normalize(k) for k in keywords if k]
    for raw in titles:
        t = normalize(raw)
        if not t or _NEGATIVE.search(t) or _OFF_TOPIC.search(t):
            continue
        if terms and not any(term in t for term in terms):
            continue
        if (_DISK.search(t) and _BUSINESS.search(t)) or (_AI.search(t) and _TOOL.search(t)):
            return True
    return False


def team_signals(text, cat=None):
    s = normalize(text)
    if not s or _NEGATIVE.search(s) or _OFF_TOPIC.search(s):
        return False, False
    marker = _TEAM.search(s)
    allowed = (cat or {}).get("team_keywords")
    present = bool(marker and (allowed is None or any(normalize(k) in s for k in allowed if k)))
    return present, bool(_MULTI.search(s))


def assess(category, title, body="", cat=None, profile=()):
    """Require the work itself to establish the topic before using author evidence."""
    t = normalize(title)
    intro = normalize(body)[:800]
    if not t or _OFF_TOPIC.search(t) or _NEGATIVE.search(t + "。" + intro):
        return Topic("skip", "主题不符或明确拒绝推广")
    disk = _DISK.search(t)
    ai = _AI.search(t)
    product = "网盘" if disk else ("AI 工具" if ai else "")
    business = _BUSINESS.search(t)
    incident = _INCIDENT.search(_NO_INCIDENT.sub("", t))
    if category == "c3_cheat":
        if not business and not (incident and _BUSINESS.search(intro)):
            return Topic("skip", "标题缺少拉新业务或结算纠纷依据", needs_body=bool(incident))
        issue = incident or _INCIDENT.search(_NO_INCIDENT.sub("", intro[:180]))
        if not issue:
            return Topic("skip", "作品主题未确认扣量、拖欠结算或跑路", needs_body=True)
        return Topic("complaint", f"拉新项目涉及「{issue[0]}」，只回复实际投诉者")
    if incident and business:
        return Topic("skip", "结算纠纷作品只走被坑经历型，不能评论作者")
    if business and category == "c2_team":
        team, volume = team_signals(t + "。" + intro, cat)
        for line in profile:
            p = normalize(line)
            if not _BUSINESS.search(p):
                continue
            has_team, has_volume = team_signals(p, cat)
            team, volume = team or has_team, volume or has_volume
            if team and volume:
                break
        if team and volume:
            return Topic("post", f"确认「{business[0]}」、团队身份和多人执行或批量数据")
        return Topic("skip", "缺少团队身份" if not team else "缺少多人执行或批量数据", needs_body=True)
    if category not in ("c1_wangtui", "c4_tool"):
        return Topic("skip", "标题缺少拉新或推广业务依据")
    if category == "c1_wangtui" and business and product:
        return Topic("post", f"{product}相关，标题含「{business[0]}」", product)
    if product and (_TOOL.search(t) or (disk and "资源" in t)):
        return Topic("question", f"{product}作品，仅回复明确的推广或变现提问", product)
    return Topic("skip", "缺少网盘或 AI 工具教程及拉新依据")


_PROJECT_QUESTION = re.compile(
    r"(?:拉新项目|项目拉新|推广项目|地推项目|网推项目|app拉新|cpa拉新|拉新接单|拉新平台)"
    r".{0,20}(?:怎么做|如何做|渠道|去哪里|哪里找|去哪找|找不到人|接单|怎么推|怎么找|怎么选|如何选|入门|实操|教程|怎么结算|回填|怎么对账)|"
    r"(?:哪里找|去哪找|怎么找|怎么接|怎么选|怎么做|如何做|如何接|有没有|求推荐).{0,8}(?:拉新项目|地推项目|推广项目|拉新渠道|拉新平台)|"
    r"(?:拉新|推广)(?:渠道|平台|项目).{0,12}(?:有哪些|哪个好|怎么选|去哪找|怎么找|怎么接|怎么做|怎么结算)"
)
_OTHER_INDUSTRY = re.compile(r"淘宝|万相台|千川|无界关键词|店铺投流|电商投流|游戏公会|社群拉新|直播间拉新|拉新粉|公众号涨粉|社团招新|返现骗局")


_PROJECT_TOPIC = re.compile(
    r"拉新项目|项目拉新|推广项目|拉新渠道|拉新平台|地推(?:项目|团队|渠道|接单)|网推项目|拉新接单|"
    r"(?:app|cpa|软件|应用|地推|网推)拉新|拉新(?:团队|代理|工作室|实操|教程|怎么做|如何做|接单)"
)


def assess_work(platform, key, title, body="", cat=None):
    """Decide on the work itself. A direct Zhihu post keeps the search category."""
    if platform != "zhihu" or key not in ("c1_wangtui", "c2_team"):
        return assess(key, title, body, cat)
    t, intro = normalize(title), normalize(body)[:800]
    if not t or _OFF_TOPIC.search(t) or _OTHER_INDUSTRY.search(t) or _NEGATIVE.search(t + "。" + intro):
        return Topic("skip", "主题无关或明确拒绝推广")
    if _INCIDENT.search(_NO_INCIDENT.sub("", t)):
        return Topic("skip", "结算纠纷只回复实际投诉者")
    disk, ai = _DISK.search(t), _AI.search(t)
    product = "网盘" if disk else ("AI 工具" if ai else "")
    business = _BUSINESS.search(t)
    if business and (product or _PROJECT_TOPIC.search(t) or _PROJECT_QUESTION.search(t)
                     or (_PROJECT_QUESTION.search(intro[:240]) and not _OTHER_INDUSTRY.search(intro[:240]))):
        # The team signal selects wording only. It cannot block a relevant work.
        if key == "c2_team" and all(team_signals(t + "。" + intro, cat)):
            return Topic("post", "拉新团队有批量执行信息，直接评论作品")
        return Topic("post", f"作品明确涉及「{business[0]}」，直接评论作品", product or "项目")
    if product and (_TOOL.search(t) or (disk and "资源" in t)):
        return Topic("question", f"{product}普通教程，仅回复明确的推广或变现提问", product)
    return Topic("skip", "缺少具体的拉新项目或推广渠道依据", needs_body=bool(business and not body))


def asks_about_promotion(text):
    s = normalize(re.sub(r"^回复\s*@[^:：]+[:：]", "", text or ""))
    if _NO_INTENT.search(s) or re.search(r"推广.{0,6}(?:怎么|如何)(?:关掉|关闭|取消|屏蔽|举报|去掉|删除)", s):
        return False
    for part in re.split(r"[。!;，,、]", s):
        if re.search(r"(?:分清|区分|明确|弄清|看清|知道|搞清楚)哪些是", part):
            continue
        if _USAGE.search(part):
            continue
        if _QUESTION.search(part) or re.search(r"(?:工具|软件|网盘|分享|转存|这个|这种).{0,8}(?:如何|怎么|咋|怎样|能不能).{0,5}赚钱", part):
            return True
    return False


def settlement_complaint(text, keywords):
    s = normalize(text)
    if _NO_COMPLAINT.search(s) or not (any(normalize(k) in s for k in keywords if k) or _INCIDENT.search(s)):
        return False
    return bool(_COMPLAINT.search(s) or _INCIDENT.search(s) or (
        re.search(r"被骗|被坑|割韭菜|黑心|拖着", s) and
        re.search(r"拉新|推广|结算|佣金|回款|渠道|平台|项目", s)
    ))


def choose_target(topic, comments, cat, identity, current_user, owner):
    if not current_user or not owner:
        return None
    candidates = []
    for comment in comments:
        author = str(comment.get(identity) or "")
        if author and author in (str(current_user or ""), str(owner or "")):
            continue
        if not comment.get("id") or not author or comment.get("can_reply") is False or comment.get("deleted"):
            continue
        text = comment.get("text") or ""
        if topic.action == "question" and asks_about_promotion(text):
            candidates.append(comment)
        elif topic.action == "complaint" and settlement_complaint(text, cat.get("reply_keywords", [])):
            candidates.append(comment)
    return max(candidates, key=lambda c: c.get("ctime") or 0, default=None)


def prioritize(candidates, category, cat):
    """Stable ordering only. Recheck the authoritative title after loading details."""
    def rank(cand):
        title = cand.get("title")
        if not title:
            return 2
        action = assess(category, title, cat=cat).action
        return {"post": 0, "complaint": 0, "question": 1, "skip": 3}[action]
    return sorted(candidates, key=rank)

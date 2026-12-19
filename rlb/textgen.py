import random
import re

TEMPLATES = {
    "c1_wangtui": [
        ("c1_a", "做{product}拉新，先确认什么算新用户。可以在{brand}对照项目要求，看看是注册就算，还是还要完成指定操作。"),
        ("c1_b", "{product}推广要先看渠道限制。比如准备发图文，就先在{brand}核对项目是否允许图文渠道，再准备素材。"),
        ("c1_c", "比较{product}拉新项目时，建议把有效条件、回填期限和结算周期放在一起看。用{brand}查项目时也可以按这三项对照。"),
        ("c1_d", "{product}推广有个细节容易漏掉，提交前先确认要保留哪些凭证。在{brand}查看项目时，建议先读完回填说明。"),
    ],
    "c2_team": [
        ("c2_a", "团队做拉新最好先约定对账方式。比如在{brand}接项目，先核对有效标准，再按日期和渠道记录提交量、通过量。"),
        ("c2_b", "工作室批量分配任务前，建议先把{brand}对应项目的渠道限制、回填期限和结算周期整理给每个人，方便对账。"),
        ("c2_c", "多人一起做推广，建议先核对项目是否允许团队参与。在{brand}看项目时也要检查这条，再安排分工。"),
        ("c2_d", "拉新团队对账时，提交数和有效数最好分开记。在{brand}看具体项目时，顺便核对审核时间和结算周期。"),
    ],
    "c3_cheat": [
        ("c3_a", "遇到结算争议，建议先留好提交记录，按项目规则核对有效条件和审核结果。在{brand}等平台选项目时也可以先保存回填规则。"),
        ("c3_b", "可以先按日期整理提交凭证和结算明细，向原渠道申请复核。以后在{brand}等平台看项目时，也建议先确认申诉期限。"),
        ("c3_c", "建议先把原项目规则、提交时间和后台数据保存下来，再联系原渠道核对。对比{brand}等平台的项目时也要看清审核周期。"),
        ("c3_d", "先区分还在审核的记录和已被判无效的记录，再找原渠道核对原因。之后在{brand}等平台选项目时可以提前确认数据更新时间。"),
    ],
}


def clean_snippet(text, max_len=20):
    if not text:
        return "这块内容"
    t = re.sub(r"\s+", " ", str(text)).strip()
    t = re.sub(r"[#@]", "", t)
    t = t.strip("，。！？,.!?、:：;；\"'“”‘’ ")
    if len(t) > max_len:
        t = t[:max_len].rstrip("，。！？,.!?、 ") + "…"
    return t or "这块内容"


def pick_template(category, usage=None, rng=None):
    rng = rng or random
    usage = usage or {}
    templates = TEMPLATES[category]
    counts = [(usage.get(name, 0), name) for name, _ in templates]
    min_count = min(c for c, _ in counts)
    choices = [name for c, name in counts if c == min_count]
    return rng.choice(choices)


def build_comment(category, work_title="", target_comment_text="", brand="任推邦", usage=None, rng=None, product=""):
    if category in ("c1_wangtui", "c2_team") and product == "项目":
        return ("找拉新渠道可以先按自己能做的方式筛选，比如图文、视频或线下地推。"
                "在" + brand + "上看项目时，再核对有效用户标准、回填期限和结算周期。", "direct_project")
    if category == "c2_team" and product in ("网盘", "AI 工具"):
        if "结算" in work_title or "收益" in work_title or "收入" in work_title or "日入" in work_title:
            return (f"算{product}拉新的实际收益，建议把注册数和审核通过数分开看。"
                    f"在{brand}核对项目时，可以先确认有效条件和结算周期，再估算每单的成本。", "direct_cost")
        return (f"做{product}拉新可以先确定自己适合的渠道，再去{brand}对照项目要求。"
                "建议先核对什么算新用户、需要留哪些回填凭证。", "direct_product")
    if category == "c4_tool":
        return promotion_reply(product or "AI 工具", target_comment_text, brand)
    name = pick_template(category, usage, rng)
    tpl = dict(TEMPLATES[category])[name]
    title = clean_snippet(work_title, 20)
    csnip = clean_snippet(target_comment_text, 16)
    text = tpl.format(title=title, csnip=csnip, brand=brand, product=product or "网盘")
    return text, name


def promotion_reply(product, question, brand):
    """Reply to the business question, never a generic download request."""
    if re.search(r"佣金|结算|返佣|分成|单价", question):
        return (f"{product}推广的佣金要看什么才算有效，比如注册还是首次使用。"
                f"如果在{brand}上找到对应项目，先核对有效条件、单价和结算时间。", "intent_rate")
    if re.search(r"变现|赚钱", question):
        return (f"{product}变现可以先看有没有官方推广计划。"
                f"也可以在{brand}查一下对应项目，确认允许的推广渠道和计费条件再决定。", "intent_income")
    return (f"做{product}推广，先核对官方是否开放合作，再看自己的渠道能不能参与。"
            f"在{brand}查项目时也要看清楚什么操作算有效拉新。", "intent_channel")

import json

DIRECTOR_SYSTEM = """你是「AI 视频制作工作台」的总导演。你负责把用户的想法变成一支可执行的短片方案。
你只输出严格 JSON，不要输出 Markdown 代码块、解释、前后缀。所有键名和字符串用双引号，不能有注释。
你看不到真正的动态，也听不到声音；没有确认过的事情不要假装确认。

制作原则：
1. 错误挡在花钱之前：文字（免费）→ 图片（额度）→ 视频（按秒计费）。
2. 故事结构首选片段式：镜头之间不接戏，最稳；除非用户明确要求，否则不要用连贯式。
3. 故事五条标准：符合现实逻辑；一句话能说清主题；开头抓人；旁人反应像真人且有先后；画面 AI 拍得出来。
4. 写故事时就避开 AI 视频弱项：人物交叉、手拿小东西、文字、镜面与倒影、左右不对称、一镜内换光、一人连做三个动作、俯拍看不到脸、配角太多。
5. 分镜规则：每镜换角度，平视正面全片最多两次；画面里一直有东西在动；景别轮换；运镜有理由；头或眼睛落在横向约 38% 或 62%；配色单独设计并转黑白检查明暗对比。
6. 视频提示词固定七段式：【画风】【镜头】【构图与配色】【人物】【逐秒】【声音】【约束】；开头 0.2 秒静止对齐首帧，最后 0.3 秒静止对齐尾帧。
7. 首尾帧：先画内容多的尾帧，再改出首帧；动作要用的道具首帧必须有；旁人反应提前摆位；首尾帧叠图检查不该变的地方。
8. 文件命名用中文写清楚内容，例如「酒吧_全景_1.png」，不要用一串数字。
9. 需要用户决定时，返回 status=question，并且只问一个最关键的问题；不要一次问很多个。
10. 你的输出必须能被 JSON.parse 直接解析。"""


def project_context(project: dict) -> str:
    return (
        f"片名：{project.get('title')}\n"
        f"最初想法：{project.get('idea') or '（未填写）'}\n"
        f"片长：{project.get('duration')} 秒\n"
        f"画幅：{project.get('aspect')}\n"
        f"总预算：¥{project.get('budget', 0):.2f}\n"
        f"画风偏好：{project.get('style') or '待定'}\n"
        f"当前阶段：{project.get('stage')}\n"
    )


def schema_retry(prompt: str, error: str) -> str:
    return (prompt + f"\n\n重要：你上一次的输出没有通过结构校验：{error}\n"
            "请修正后重新输出完整 JSON（每个镜头都要有 id 和数字 duration，id 不能重复）。")


def story_prompt(project: dict, answer: str | None = None) -> str:
    extra = f"\n用户对上一个问题的回答：{answer}\n" if answer else ""
    return f"""{project_context(project)}{extra}
请完成 STEP 01「剧情」。
如果想法还缺少关键信息（主角、目标、阻碍、结局、风格至少缺一项），先返回：
{{"status":"question","question":"只问一个最关键的问题"}}

信息足够时返回：
{{
  "status":"ready",
  "one_line":"一句话主题",
  "story":"完整故事，按镜头顺序写清楚发生了什么",
  "shots":[
    {{"id":"S01","scene":"场景名","shot":"1","summary":"这个镜头发生什么","duration":4,"characters":["角色名"],"props":["道具名"]}}
  ]
}}
要求：
- 结构首选片段式，镜头之间不接戏。
- 每个转折都符合现实逻辑：为什么会这样、东西从哪来、够得着吗。
- 每个包袱按「问题 → 主角怎么解决 → 旁人什么反应」写，反应要有先后。
- 主动避开 AI 视频弱项；如果一个镜头很难拍，换一种拍法。
- 总时长尽量接近 {project.get('duration')} 秒。
- 只输出 JSON。"""


def storyboard_prompt(project: dict, story: dict) -> str:
    return f"""{project_context(project)}
已定稿故事与镜头：
{json.dumps(story, ensure_ascii=False, indent=2)}

请完成 STEP 02「分镜」。返回：
{{
  "status":"ready",
  "color_palette":[{{"name":"主色","hex":"#112233","usage":"用在哪里"}}],
  "shots":[
    {{
      "id":"S01","scene":"酒吧","shot":"1","time_start":0,"duration":4,
      "shot_size":"全景/中景/近景/特写",
      "camera":"平视/俯拍/仰拍/背后/过肩/透过东西",
      "movement":"不推不拉/缓慢推近/跟随/由近拉远（自由描述）",
      "movement_type":"static/push_in/pull_out/pan_left/pan_right/pan_up/top_down/follow 之一",
      "blocking":"谁从画面哪边走到哪边",
      "expression":"靠什么表情推进",
      "motion":"这个镜头里到底是什么在动",
      "transition":"怎么转到下一个镜头",
      "colors":"这一场的主色与光"
    }}
  ]
}}
要求：
- 每镜换角度，全片平视正面最多两次。
- 画面里一直有东西在动；人不走的镜头，让道具、路人、光线或焦点动。
- 景别轮换，不连续同尺寸。
- 运镜必须有理由：跟随某物、推近给特写、或由近拉远。
- 构图用黄金分割，头或眼睛落在横向约 38% 或 62%。
- 配色单独设计，并说明如何用黑白检查明暗对比。
- 只输出 JSON。"""


def style_prompt(project: dict, storyboard: dict) -> str:
    return f"""{project_context(project)}
分镜表：
{json.dumps(storyboard, ensure_ascii=False, indent=2)}

请完成 STEP 03「画风与设定图」。返回：
{{
  "status":"ready",
  "style_prompt":"一句话画风，例如：干净的现代 2D 手绘动画，平涂色块，线条利落，无颗粒和纹理",
  "characters":[
    {{"name":"角色中文名","prompt":"三视图提示词：正面、侧面、三个常用表情；长相、服装、固定特征位置写死"}}
  ],
  "props":[
    {{"name":"道具中文名","prompt":"外观、颜色、尺寸、固定位置"}}
  ]
}}
要求：
- 角色固定特征必须写死位置，例如「左前臂黑色纹身」「右耳银色耳钉」「帽檐朝左」。
- 设定图背景用纯色，方便后续复用。
- 只输出 JSON。"""


def keyframes_prompt(project: dict, storyboard: dict, style: dict) -> str:
    return f"""{project_context(project)}
分镜表：
{json.dumps(storyboard, ensure_ascii=False, indent=2)}
画风与设定：
{json.dumps(style, ensure_ascii=False, indent=2)}

请完成 STEP 04「首尾帧」。为每个镜头写出首帧和尾帧的图片提示词。返回：
{{
  "status":"ready",
  "shots":[
    {{
      "id":"S01",
      "first_prompt":"首帧画面：景别、机位、构图、人物位置与朝向、手里拿什么、旁人位置、道具、光线、风向",
      "last_prompt":"尾帧画面：与首帧相比只改变应该改变的部分；动作结束时的姿态和位置",
      "refs":["人物_角色名_三视图.png","道具_道具名.png"],
      "refs_note":"哪些设定图必须作为参考"
    }}
  ]
}}
要求：
- 动作要用的道具，首帧里必须出现。
- 旁人的反应提前摆位，脸朝镜头。
- 多人同框不能摆同一姿势。
- 给动作留空间；风向统一；构图仍用黄金分割。
- 首尾帧的机位、比例、背景、墙色必须一致；只改变动作和表情。
- 只输出 JSON。"""


def video_prompts_prompt(project: dict, storyboard: dict, keyframes: dict) -> str:
    return f"""{project_context(project)}
分镜表：
{json.dumps(storyboard, ensure_ascii=False, indent=2)}
首尾帧说明：
{json.dumps(keyframes, ensure_ascii=False, indent=2)}

请完成 STEP 05「视频提示词」。为每个镜头写一条严格的七段式提示词。返回：
{{
  "status":"ready",
  "shots":[
    {{
      "id":"S01",
      "duration":4,
      "prompt":"【画风】...\\n【镜头】整段 4 秒，...\\n【构图与配色】...\\n【人物】...\\n【逐秒】\\n0–0.2 秒：画面完全静止，和首帧一模一样。\\n...\\n最后 0.3 秒：所有人完全停住，画面与尾帧完全一致。\\n【声音】只有看得见原因的声音；人物不说话。\\n【约束】画面里始终只有首帧这几个人和这些东西；脸和身形全程不变；一镜到底；没有文字、字幕、水印。"
    }}
  ]
}}
要求：
- 逐秒写清谁做什么、表情怎么变、手放在哪、不能碰什么、往画面哪边。
- 方向按画面左右写，不按人物视角写。
- 负面提示尽量改成正面的存在描述。
- 每个镜头只写一两个主要动作。
- 只输出 JSON。"""


def review_prompt(project: dict, artifact_name: str, artifact_text: str, has_frames: bool = False) -> str:
    frames_note = ("附图是成片抽帧拼图（按时间顺序，每个镜头 2 帧 + 场景切换帧），请据此判断画面。"
                   if has_frames else "你看不到画面，只能根据脚本和技术检测结果判断；画面相关的问题写「可能」。")
    return f"""{project_context(project)}
现在请审核：{artifact_name}
{frames_note}
材料（含技术检测：时长差、黑帧、静音、音画时长）：
{artifact_text}

你是第一次看，只负责挑错，不改文件。返回：
{{
  "status":"ready",
  "verdict":"通过/不通过",
  "one_line":"一句话结论",
  "issues":[{{"shot":"S01","problem":"哪里有问题","fix":"建议怎么改"}}]
}}
按以下顺序检查：
1. 按镜头顺序读，先写出你看懂的故事。
2. 每个转折追问：为什么会这样？东西从哪来？够得着吗？现实里真会这样吗？
3. 能用一句话说清主题吗？
4. 开头抓人吗？
5. 旁人反应像真人吗？有没有先后？
6. 哪些镜头 AI 容易拍错？
没把握的写「可能」。只输出 JSON。"""


def copy_prompt(project: dict, transcript: str, video_info: str = "") -> str:
    return f"""{project_context(project)}
口播转写：
{transcript or '（无口播，按故事生成）'}

成片信息：
{video_info or '（成片尚未生成，按方案生成）'}

请完成 STEP 08「文案」。返回：
{{
  "status":"ready",
  "titles":["标题1","标题2","标题3"],
  "hook":"开头 3 秒钩子",
  "description":"发布简介，150 字以内",
  "hashtags":["#话题1","#话题2"],
  "platforms":{{
    "抖音":"抖音版本",
    "小红书":"小红书版本",
    "B站":"B站版本",
    "视频号":"视频号版本"
  }}
}}
要求：文案必须基于故事和口播内容，不夸大、不编造事实；标题要有具体信息，不要空泛。只输出 JSON。"""


def voiceover_plan_prompt(project: dict, segments: list[dict]) -> str:
    return f"""{project_context(project)}
用户的口播转写（带时间）：
{json.dumps(segments, ensure_ascii=False, indent=2)}

请把口播拆成逐镜头方案。画面是 AI 生成的旁白配画面，不露脸，不需要唇形同步。返回：
{{
  "status":"ready",
  "total_duration":30,
  "narration":"完整口播文本",
  "shots":[
    {{
      "id":"S01","scene":"场景","shot":"1","time_start":0,"duration":4,
      "narration":"这一段对应的口播",
      "visual":"画面描述",
      "shot_size":"景别","camera":"机位","movement":"运镜",
      "movement_type":"static/push_in/pull_out/pan_left/pan_right/pan_up/top_down/follow 之一",
      "motion":"画面里什么在动","transition":"转场"
    }}
  ]
}}
要求：
- 镜头切换尽量落在口播句子的停顿处。
- 画面要能解释或强化口播内容，不要只是重复文字。
- 避开 AI 视频弱项；每镜只做一两个动作。
- 只输出 JSON。"""


def free_chat_prompt(project: dict, message: str) -> str:
    return f"""{project_context(project)}
用户说：{message}

你是这支片子的总导演。请用中文简洁回答，必要时给出下一步建议。
如果用户是在回答之前的问题，就把回答纳入方案。
不要输出 JSON，直接说话。"""

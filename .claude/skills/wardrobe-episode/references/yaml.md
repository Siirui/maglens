# episode.yaml：怎么写

`~/Projects/maglens-hand-drawn/episodes/<期号>/episode.yaml` 是一期的全部内容。最完整的例子是 `episodes/ouatih/episode.yaml`，
它开头的注释是字段说明的原文（改了导入规则就一起改那段注释）。导入代码在 `maglens/wardrobe.py`，各字段的长度上限以那里的 `_text(…, N)` 为准。

## 目录
- 骨架（只用真海报和剧照时需要的字段）
- 字段说明和上限
- 圆点
- 中文文案的规矩
- 手绘留下来的字段

## 骨架

```yaml
episode_id: <期号>              # 小写字母、数字、- 和 _；网址里用：#/wardrobe/<期号>
series_label: "MAGLENS · 电影衣橱"
issue_no: "VOL.02"
published_at: "2026-12-20"

film:
  zh: "中文片名"
  en: "English Title"
  year: 2019
  setting: "1969 年，洛杉矶"                 # 网站显示「时间地点 · …」
  director: "导演中文名"
  costume_designer: "中文名（English Name）"
  subtitle: "一句话：这一期看什么"           # 不要再写导演、服装设计（上面已经单独显示）
  synopsis:                                   # 最多 5 段、每段 200 字以内，不剧透结局
    - "第一段：时代和背景。"
    - "第二段：主要人物。"

mag_tags: ["电影", "美式休闲"]               # 只能用 maglens/tags.py 的固定词表；页尾「在杂志里接着看」用

posters:                                      # 网站按 official → regional → still → in_film 分组
  - id: duo
    file: assets/<期号>/posters/p1_duo.jpg
    label: "双人"                             # 24 字以内，缩略图下面的名字
    kind: official                            # official / regional / still / in_film
    note: "一两句：这张是什么、上面的人穿的是哪套。"   # 240 字以内
    source: "https://www.impawards.com/…"     # 这张图所在的页面
    cast: {rick: musso, cliff: aloha}         # 这张图上谁穿哪套
    pins:
      - {item: rick_car_coat, at: [0.85, 0.36]}
      - {item: rick_turtleneck, at: [0.79, 0.215], zoom: 2}

characters:
  rick:                                       # 角色 id
    name: "Rick Dalton"                       # 角色名照原文
    zh_role: "过气西部片电视明星"
    actor: "莱昂纳多·迪卡普里奥"               # 真人用通用的中文译名
    portrait: assets/<期号>/posters/p10_rick.jpg   # 人物卡头像：一般是角色海报，不进图列表；4:5、宽 760px 以上（导入时长边留到 1200）
    intro: "两三句：这个人是谁、处境、性格。"   # 200 字以内
    style_line: "一句话说他的穿搭"             # 80 字以内
    looks:
      - id: musso
        poster_only: true                     # 只用海报和剧照、不画人物图的造型都写上
        label: "焦糖皮夹克"                   # 24 字以内
        when: "1969 年 2 月 8 日 · 在 Musso & Frank 见经纪人"   # 60 字以内
        vibe: "去见经纪人，先把体面穿上"       # 80 字以内，别和 zh_role 重复
        formula: "焦糖皮夹克 + 同色高领针织 + 浅驼直筒裤 + 雕花牛仔靴"
        palette: ["#8B4B2B", "#A24628", "#CBB592", "#473024", "#C8A44E"]
        annotations:                          # 单品，每套最多 8 件，按从上到下排
          - title: "焦糖色皮夹克"              # 80 字以内
            tier: confirmed                   # confirmed 有出处 / inferred 推测
            note: "一两句：特点、为什么这么穿。"  # 320 字以内
            source: "https://bamfstyle.com/…"
            sticker: rick_car_coat            # 单品的名字，圆点用它指这件
        how_to_wear:                          # 每套都要写
          tip: "今天怎么穿：一两句，能照着买、照着搭。"   # 280 字以内
          keywords: ["短款焦糖皮夹克", "锈棕薄罗纹高领", "浅驼直筒斜纹裤"]   # 最多 6 个
```

## 上限（超了导入会报，多的被去掉）

每期最多 30 张图；每张最多 16 个圆点；每个角色最多 12 套造型；每套最多 8 件单品；简介最多 5 段、每段 200 字。

## 圆点

- `at: [x, y]` 是这件衣服在图上的位置，0–1 的比例，左上角是 `[0, 0]`。点在衣服本身的中间，不要落在手上、别的衣服上或背景上。
- 读坐标：`scripts/grid.py` 给图画上 5% 的网格，看网格读数。
- `item` 写单品的 `sticker` 名。先在 `cast` 里这个人那套造型里找，找不到再找这个人别的造型（比如两套都戴的同一副墨镜）。
- `zoom`：网站上单品小图是从图上以圆点为中心放大裁出来的，默认 3 倍；半身大头的海报写 2 左右；项链、耳环这类小东西写 4。
- 两个圆点隔得太近，手机上会叠在一起、点不准，要挪开：`scripts/pinsheet.py` 按微信里 360 宽的手机粗略算，列出会挨在一起的（圆点连外圈：海报上 34px，剧照上 30px）。
- 别压在角落的水印或片名字上：小图会把它一起裁进来。
- 每件单品至少要在一张图上有圆点：导入时会报「网站上看不到」。

## 中文文案的规矩

- 简体中文，短句，直接；数字和中文之间空一格（`1969 年 2 月 9 日`）。
- 年代写「60 年代」，不写「60s」。
- 真人（导演、演员、真实人物）用通用的中文译名；片中角色名照原文（Rick Dalton）。
- `when` 写「日期 · 场景」；不知道日期就只写场景（「回忆 · 60 年代后期的电视剧片场」）。
- 简介、note 不剧透结局。
- 不知道的就不写，不编；推测的单品标 `tier: inferred`。
- 每套都写 `how_to_wear` 的 `tip` 和 `keywords`，`vibe` 别和 `zh_role` 说同一件事。

## 手绘留下来的字段

`person_desc`、`outfit_desc`、`sticker_prompt`、`pose_desc`、`background`、`figure`、`anchor`、顶层的 `assets`、`style`、`cover`、`hero_scene`、`highlights`、`title_line`
都是给手绘生图（agy）或小红书拼图用的。现在只用真海报，新的一期可以不写；ouatih 里已有的不要删，以后画手绘还要用。

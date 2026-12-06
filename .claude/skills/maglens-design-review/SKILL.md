---
name: maglens-design-review
description: 给 MagLens 的页面做一次设计 review（看设计和体验，不看代码）：派一个子 agent 在本机预览里像第一次来的读者一样点一遍，量电脑、平板、手机几种尺寸和深浅色，查键盘、读屏、触屏和文案，交回分级的问题清单；核对以后交给用户挑，再照着改。用户说「起一个设计 review」「看看还有什么能提升」「从设计角度挑毛病」「review 一下 UI / 体验 / 排版」，或者一个页面（电影衣橱、日潮速报、书架、阅读页）改完一大轮、想在上线前找人从头看一遍时，都用这个 skill。Use for a design/UX review of a MagLens page; for a code review use /code-review instead.
---

# MagLens 设计 review

做法来自两个公开的东西，按 MagLens 自己的规矩改过：OneRedOak/claude-code-workflows 的 design-review agent（先在真页面上走一遍，再看代码；分级报告）
和 Vercel 的 Web Interface Guidelines（键盘、焦点、点击范围、对比度这类清单）。需要原文时去 GitHub 看，不要复制进仓库。

## 1. 准备

- **定范围**：看哪几页。网址：书架 `#/`、阅读页 `#/m/<期id>/<页>`、主题 `#/t/<主题>`、日潮速报 `#/news`、电影衣橱目录 `#/wardrobe`、一期 `#/wardrobe/<期号>`。
  阅读页本身一般不在范围里，除非这次改的就是它。
- **起好预览**，review 的子 agent 不许自己起停服务：
  - 电影衣橱用测试副本（`wardrobe-episode` skill 的 `scripts/preview.sh`），在 8766；
  - 别的页面用本机只读预览 8765（`python run.py --manual`，真数据，只读）。
  先自己打开一下，确认页面出得来。
- **写下背景**，填进提示词：这次改了什么、用户最近说过的意见（让 reviewer 先确认这些落地了，再往外看）、已经定了不用再提的（Logo 定稿；用户明确要的东西；上一轮故意没改、在 DEVLOG「已知问题」里写了原因的）。

## 2. 派 reviewer

- 用 Agent 工具，`subagent_type: general-purpose`，后台跑。提示词照 `references/prompt.md` 填空，整段发过去：它只知道提示词里写的东西。
- 只派一个。它跑的时候别自己也去挑毛病：你看过代码、知道改了什么，看法会和它搅在一起，失去「新眼睛」的意义。可以先去准备第 5 步要用的截图脚本。
- 它会用 Playwright 写脚本截图，脚本和截图都放在 scratchpad 下的一个文件夹里。

## 3. 核对报告

reviewer 的报告语气都很笃定，错的也一样。交给用户之前：
- 每条都打开它给的截图（Read）看一眼，问题真的在吗；没截图的、写了「不确定」的，自己复现一下。
- 去掉看错的（比如把 `.admin-only` 的东西当成读者能看到的）、和产品规矩冲突的（比如建议加一堆选项、改 Logo）、和用户以前的决定冲突的。
- 留下的每条记一句你的判断：要改 / 可改可不改 / 不建议改，为什么。

## 4. 交给用户

用中文写，短：
1. 整体判断（reviewer 说哪些好、该保留）；
2. 最值得做的几件事；
3. 分组的问题清单（版式和视觉、交互和无障碍、数字和入口、文案），每条一句话说问题、一句话说怎么改；
4. 你建议不改的，和原因；
5. reviewer 没法验证的（真 iPhone、微信内置浏览器之类）。

可以附几张最能说明问题的截图（SendUserFile）。问用户改哪些，或者「都按建议改」。

## 5. 照着改

- 开功能分支，照 `CLAUDE.md` 的规矩：颜色只用 `:root` 变量、深色模式一起改、手机 375 / 360 宽都看、字体本地、不加框架。
- 一组一组改（版式、交互、数字和入口、文案），每组改完：`tests/test_frontend.py` 跟着改，测试和 pyflakes 全过。
- 电影衣橱的文案问题改在手绘工作区的 yaml 里，照 `wardrobe-episode` skill 导入测试副本再看。
- 全改完：写 DEVLOG（这次改了什么、哪些没改和原因），跑 `/code-review`，查出的问题修完再 review，直到没有要改的。
- 用 reviewer 当时的尺寸和页面重新截图，拼成「改之前 / 改之后」对照发给用户。
- 合并和上线照 `CLAUDE.md` 的「做完一件事之后」：review 没问题就可以合并、做常规同步。用户说过这一轮要先看过再上线的，等用户点头。

## 更新这个 skill

提示词模板在 `references/prompt.md`：产品规矩变了（`CLAUDE.md` 的「写代码的规矩」）就同步改里面的「The product's own design rules」；要多查什么尺寸、什么情况，改「Method」那一节。

# 开窗 · 自己的 AI 日报模板

用这个模板，你的 AI 每天早上 8 点会自动做三件事：

1. 从约 50 个优质信源（arXiv、Hugging Face 每日论文、Nature、Quanta、Dezeen、Aeon……）拉取最近几天的内容；
2. 按你的兴趣挑 10 条，读原文写成中文卡片，再写一篇 5–8 分钟的早报；
3. （可选）用豆包语音配音。

结果发布在你自己的 GitHub Pages 上，在 [开窗](https://pilecarrot.github.io/kaichuang/) 里订阅就能看。不需要服务器，GitHub Actions 免费额度足够。

## 三分钟配好

1. **复制仓库。** 点右上角绿色的 **Use this template → Create a new repository**，选 Public。
2. **填模型 key。** 进新仓库的 **Settings → Secrets and variables → Actions → New repository secret**，名字填 `LLM_API_KEY`，值填你的 key。
   - 默认用 [DeepSeek](https://platform.deepseek.com/)，每天大约几分钱。
   - 换别家：在同一页的 **Variables** 标签里加 `LLM_BASE_URL` 和 `LLM_MODEL`。任何 OpenAI 兼容接口都行，比如通义千问、Kimi、OpenAI、Claude。
3. **打开网页发布。** 进 **Settings → Pages**，Source 选 **GitHub Actions**。
4. **跑第一次。** 进 **Actions → 每日更新 → Run workflow**。大约 3–5 分钟后，打开 `https://你的用户名.github.io/仓库名/`，点「在开窗里订阅」。

之后每天早上 8 点会自动更新。

## 按自己的口味改

- **`prefs.json`**：一句话介绍你自己、关注标签和权重、内容类型比例、每天几条。
- **`sources.json`**：信源清单。可以加删 RSS，每条可以设默认类型、标签、只取最近几天。
- **`feed.json`**：改 `name`，它会显示在开窗里。

## 配音（可选）

1. 开通 [豆包语音合成大模型](https://console.volcengine.com/speech/new/)，大约 1.5 元每万字，一篇早报约 0.3–0.4 元。
2. 把 API Key 存为 secret `VOLC_API_KEY`。
3. 想换声音：在 Variables 里加 `VOLC_VOICE`（音色 ID）和 `VOLC_VOICE_NAME`（显示的名字）。

不配的话，开窗会用手机自带的声音朗读。

## 只有 Claude / ChatGPT 会员、没有 API？

会员不能给 GitHub Actions 用。不过 Claude 桌面版有「定时任务」：可以让它每天在你自己的电脑上，按同样的流程生成内容，再推送到这个仓库。开窗官方的内容就是这样做的。这部分的教程还在写。

## 格式

内容格式见 [FEED.md](FEED.md)。只要产出同样格式的 JSON，用什么工具生成都可以。

## 注意

- 生成的卡片和早报是 AI 根据原文写的，难免出错，重要的事请点进原文核对。
- 数据和 key 都在你自己的仓库里，开窗不会收集。

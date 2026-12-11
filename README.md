# 礼物素材生产台 · 多 Agent 管线在线演示

笔试作品演示，非官方工具。

- **实时版（主链接）**：https://gift-pipeline-live.onrender.com/ ：打开就能下单，后台真实调用火山方舟模型生成。免费服务器闲置后会休眠，第一次打开要等约 1 分钟。
- **回放备用版**：https://wangkiki913-eng.github.io/gift-pipeline-demo/ ：只回放真实运行记录，不调用模型。实时版休眠或不可用时可以看这个。

4 个 Agent（文化策划 → 生成 → 质检 → 打包）加一个断路器，每一轮的生成图、质检结论、修改意见、熔断原因都能逐步查看。

- 断路器熔断后，这一单不自动交付任何图，直接转人工，并自动记录这个地区缺什么数据；补齐后试跑 1 单，通过才恢复自动生产。
- 支持批量下单：每行一单，同时最多跑 2 单，其余排队；某个地区熔断后，同一批里这个地区剩下的单自动暂停。
- 手机画面里的主播、弹幕和金币定价是模拟数据；生成图、质检结论、遮挡比例和耗时是真实运行结果。

## 仓库结构

| 路径 | 内容 |
|---|---|
| `index.html` `static/` `data/` `media/` | 回放备用版（GitHub Pages，纯静态） |
| `live/` | 实时版的后端与网页：Python 标准库 HTTP 服务 + Pillow/numpy，历史记录图片已压缩为 WebP |
| `render.yaml` | 实时版在 Render 上的部署配置 |

## API Key 放在哪里

API Key **不在网页里，也不在这个仓库里**。它只保存在服务器的环境变量 `ARK_API_KEY` 中，由后端读取后调用模型，浏览器拿不到它。

## 部署实时版（Render）

1. 用 GitHub 账号登录 render.com，选 **New → Blueprint**，再选这个仓库。
2. Render 会读取 `render.yaml`，提示填写 `ARK_API_KEY`：粘贴火山方舟的 API Key，然后点 Apply。
3. 部署完成后，访问地址就是 `https://<服务名>.onrender.com/`。

如果不用 Blueprint，也可以选 **New → Web Service** 手动填写：

- Root Directory：`live`
- Build Command：`pip install -r requirements.txt`
- Start Command：`python platform_app/server.py`
- 环境变量：`ARK_API_KEY`、`ARK_BASE_URL`、`ARK_VLM_MODEL`、`ARK_IMAGE_MODEL`，取值见 `render.yaml`

说明：

- 免费实例的磁盘是临时的。服务器重启后，新下的单会清空，恢复成初始的历史记录。
- 每一单都会消耗火山方舟额度：每单最多生成 3 次图，外加若干次文字模型调用。

# AI Screen Solve — v2.1

作者：马超（@machao）

一个本地运行的截屏解题助手。电脑端通过鼠标触发静默整屏截图，交给视觉语言模型解析，结果以流式方式实时展示在电脑和手机网页上。v2.1 在 v2.0 基础上新增了「前端实时调整裁剪边距」：上、左、右、下四个方向的裁剪像素都可在电脑或手机网页上直接修改并实时同步。

所有接口地址、凭据和模型名称都通过环境变量或本地配置文件提供，仓库中不包含任何私有信息。

个人学习与研究可自由使用；商业用途需事先获得作者书面授权，详见 [LICENSE](LICENSE)。

## 功能

- 鼠标右键单击，或鼠标左键 0.3 秒内近距离双击，静默截取整个屏幕
- **双模型对比**：可任选两个模型（允许相同），同一道题左右并排展示两路解析，每个模型可独立停止与重新请求
- **暂停服务**：选择「暂停服务」后不再接收新截屏，已在进行的题目继续跑完
- **实时裁剪边距**：网页（电脑与手机）提供「上 / 左 / 右 / 下」四个裁剪像素输入框，修改后约 0.5 秒自动同步，下次截屏立即生效
- 支持多任务并发，每次触发生成独立任务，互不覆盖
- 单个任务可随时停止，立即中断模型请求并释放并发
- 单个任务可基于原始截图重新请求，不需要重新截屏
- 结果按「核心解释 → 最终答案 → OCR 题干 → OCR 选项」顺序展示
- 模型失败时展示完整错误信息与已返回内容，不静默隐藏
- 电脑与手机通过同一局域网访问，手机扫码即用
- 手机端只能查看与管理任务，不能触发电脑截屏
- 每次运行自动归档原始截图、解答文本和 CSV 表格

## 使用场景

**<ins>主要面向电脑端的答题与自测练习：题目通常显示在电脑屏幕上，例如在线题库</ins>**、练习平台的练习模式、电子讲义、PDF 试卷或课程作业。

适用场景：

- 大学生期末复习、考研备考、专业课刷题的解析与复盘
- 练习题、题库、错题集的批量解析与整理
- 考试结束后的真题回顾与知识点讲解
- 备考自测：先自己作答，再用模型核对思路与最终答案
- 纸质或电子练习材料的截图解析与归档
- 多模型对比：同一道题用不同模型解析，比较解题路径与稳定性
- **<ins>手机作为第二屏：电脑上做题，手机上查看解析，避免来回切换窗口</ins>**

不适用场景：

- 任何正在进行的考试、测验或受监考的考核
- 明确禁止外部协助的评测环节
- 处理含他人隐私或涉密信息的屏幕内容

## 环境要求

- Python 3.10 及以上
- macOS 或 Windows
- 一个实现 `POST /v1/messages`（Anthropic 兼容协议）的模型网关

## 安装

```bash
python3 -m pip install -r requirements.txt
```

## 配置

复制两份示例配置并填入自己的信息：

```bash
cp .env.example .env
cp models.example.json models.json
```

`.env` 至少需要填写：

```text
VLM_API_BASE_URL=https://your-gateway.example.com/v1
VLM_API_KEY=your-api-key
```

`models.json` 用于声明可选模型、默认模型和推荐模型：

```json
{
  "models": ["your-vision-model-a", "your-vision-model-b"],
  "default_model": "your-vision-model-a",
  "recommended_models": ["your-vision-model-a"]
}
```

`.env` 和 `models.json` 已在 `.gitignore` 中，不会被提交。

## 运行

macOS 或 Linux：

```bash
./start.command
```

Windows：

```bat
start.bat
```

也可以手动启动：

```bash
export VLM_API_BASE_URL="https://your-gateway.example.com/v1"
export VLM_API_KEY="your-api-key"
python3 -u screen_solver_server.py
```

启动后终端会输出电脑访问地址、手机访问地址、固定端口和本次日志目录。手机连接同一局域网后，扫描电脑网页上的二维码即可打开。

首次启动会在本地生成 `.access_key` 作为网页访问密钥，后续重启保持不变，该文件不会被提交。

## 常用参数

```text
--port            监听端口，默认 48721
--model           默认模型，需在配置的模型列表中
--base-url        接口地址，默认读取 VLM_API_BASE_URL
--workers         模型并发任务数，默认 4
--trigger-mode    right_click、left_double_click 或 paused
--no-mouse-trigger 禁用全局鼠标监听
--no-browser      启动时不自动打开浏览器
```

## 系统权限

macOS 需要为运行服务的终端或 IDE 开启：

- 隐私与安全性 → 辅助功能
- 隐私与安全性 → 屏幕与系统音频录制

Windows 需要允许 Python 通过 Windows Defender 防火墙的「专用网络」，手机才能访问网页。

## 日志

每次启动会创建一个新的会话目录：

```text
log/<启动时间>/
├── requests.csv
├── answers/
└── images/
```

`requests.csv` 记录任务编号、请求次数、请求与完成时间、耗时、状态、实际模型、截图路径、错误和完整回答，并提供三个可点击的超链接列，分别打开截图、解答文本和日志目录。

`log/` 目录可以随时删除，下次启动会自动重建。

## 隐私说明

- 截图为整屏图像，可能包含屏幕上的其他内容，请按需清理 `log/`
- 凭据只从环境变量或本地 `.env` 读取，不写入代码、页面或日志
- 网页访问密钥仅保存在本机，不随仓库分发

## 使用边界

该工具面向个人学习、课后复习和自主练习场景。请勿用于任何正在进行的考试、测验或受监考的考核。

## 目录结构

```text
screen_solver_server.py   本地服务、截屏、任务调度与日志
vlm_client.py             视觉模型客户端，支持流式与取消
screen_solver.html        电脑与手机共用的单页网页
models.example.json       模型配置示例
.env.example              接口与凭据配置示例
start.command             macOS / Linux 一键启动
start.bat                 Windows 一键启动
LICENSE                   使用许可与商用授权条款
```

## 作者与授权

- 作者：马超（@machao）
- 个人学习、研究、技术评估与个人非商业使用：可直接下载运行与修改
- 商业用途：包括对外销售、付费服务、企业生产环境部署、并入商业产品或 SaaS，均需事先获得作者书面授权
- 二次分发或二次开发：须保留 `LICENSE` 与署名 `Author: 马超 (@machao)`
- 商用授权联系：https://github.com/machao101666

完整条款见 [LICENSE](LICENSE)。

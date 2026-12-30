# 阅 · YueReader

用于大量文献阅读与写作的本地 PDF 阅读器。可作为 Windows 独立窗口运行，也可在本机浏览器中使用。

## 功能

- 添加本地文件夹、拖放导入 PDF、增量索引和 SHA-256 完全重复文件识别。
- 搜索文件名、元数据、正文、摘录和笔记，并跳回命中页面；中文检索支持常见简繁写法互搜，原文及片段保持原样。
- 选字、高亮、批注、书签、阅读位置恢复，以及跨文献摘录工作台。
- 区分 PDF 页与书刊页，支持手动页码校准；导出 Markdown、BibTeX、RIS 和带目录/批注的 PDF 副本。
- 使用原生书签，或根据真实标题和目录页生成可编辑候选。扫描/OCR 文字不可靠时保留缺项，不猜章节和页码。
- 内置本地 RapidOCR 识字：当前页、指定范围或整篇处理，支持停止、续跑和失败页重试。
- 扫描页识别后可直接选字、高亮；可导出嵌入 OCR 文字层的 PDF 副本。
- 选段翻译默认在本机运行，支持中（简繁）、英、德、日、法、意互译，可复制、改译、保存为带页码的双语摘录。
- 整篇 PDF 和 DOCX 可在后台翻译、暂停、续跑、逐段校订并导出双语 Word 稿。阅读器外的选文可粘贴到文本翻译。

## 安装与启动

Windows 发行包解压后运行 `YueReader.exe`。首次启动为空文献库，在左侧来源处添加自己的文件夹。桌面窗口使用系统的 Microsoft Edge WebView2 Runtime。

发行包中的 `Install-YueReader.ps1` 可将程序复制到 `%LOCALAPPDATA%\Programs\YueReader` 并创建桌面快捷方式；它不导入或复制文献。直接运行解压目录中的程序也可以使用。

源码需要 Python 3.12。先在仓库目录运行：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.venv\Scripts\python.exe prepare_vendor.py
.venv\Scripts\python.exe desktop.py
```

只运行浏览器版本时，安装 `requirements.txt`，准备 PDF.js 后执行 `python app.py`，打开 `http://127.0.0.1:8765`。

## 数据与隐私

新安装不扫描任何目录。仅在添加来源后读取该目录中的 PDF。原文件保持不变；导入上传文件时创建本地副本，导出带批注 PDF 时另生成文件。

默认数据位置是 Windows 的 `%LOCALAPPDATA%\YueReader\data`。数据库包含文献路径、提取文本、元数据、阅读进度及批注。`data/imports` 保存手动导入的文件。文献、索引、笔记和本机配置均不属于公开源码或软件发行包。

日常阅读、全文检索、批注、OCR 和默认翻译在本机完成，服务仅监听 `127.0.0.1`。OCR 模型随程序提供。翻译模型单独部署；本机推理时按本地文件路径加载。选段翻译可以手动切换到 MyMemory 或自定义接口，此时选文会发给选定服务。整篇翻译始终使用本机模型。

可用环境变量覆盖配置：

| 配置 | 用途 |
| --- | --- |
| `READER_DATA_DIR` | 指定数据库、导入文件和 OCR 临时文件目录 |
| `READER_OCR_MODEL_DIR` | 可选：指定已有的内置 OCR 模型目录 |
| `READER_CONFIG_FILE` | 指定私有配置 JSON |
| `READER_TRANSLATION_API_KEY` | 可选：通过环境变量提供自定义翻译接口密钥 |
| `READER_PORT` | 浏览器模式端口，默认 8765 |
| `READER_NO_SCAN=1` | 浏览器模式启动时暂不自动刷新来源 |

也可复制 `local-config.example.json` 为 `local-config.json`，填写本机路径。配置文件相对路径以配置文件所在目录为基准；该文件已被 Git 忽略。打包程序查找可执行文件旁或应用数据目录中的私有配置。

## OCR、目录与可复制的扫描 PDF

在“文字 / OCR”中识别当前页，或指定一个 PDF 页码范围。程序默认按需识别，不自动处理整库；“选择整篇”会明确选择当前文献的全部页面。任务进度和已识别页面写入本地数据库，停止或重启后可继续，成功页面默认跳过。OCR 使用本机 CPU，最多四个推理线程，不需要 GPU。

识别结果包含文字及坐标，可在扫描页上选择、复制和高亮。导出中的“可复制文字的 PDF 副本”将已识别页嵌入不可见文字层，保留扫描图像并加入目录与批注。原 PDF 始终不覆盖。

目录优先使用原书签或匹配真实章首页。对于 OCR 目录表，如果尚未匹配章首页且没有人工校准的页码偏移，程序先提示校准，不猜印刷页与 PDF 页之间的差值。识字错误和特殊页码仍需要核对。

## 翻译设置

本机使用 Hy-MT2-7B 和 llama.cpp，翻译时按需启动。安装目录位于 `%LOCALAPPDATA%\YueReader\offline`，其中 `llama/llama-server.exe` 及随附 DLL 构成引擎，`model/Hy-MT2-7B-Q4_K_M.gguf` 是默认权重。可在设置中指定其他兼容的本地 GGUF，也可用环境变量 `READER_OFFLINE_ASSETS` 指向完整的引擎和模型目录。模型首次加载需要等待，连续查词复用同一进程，空闲十分钟后释放。应用退出时关闭推理进程。

选段默认走离线引擎。升级旧设置后，原先的自定义地址、模型名和加密密钥仍保留，可以手动切回。MyMemory 选文上限为 1,500 字符，自定义 Chat Completions 接口为 6,000 字符，本机选文为 24,000 字符。整篇文档使用单独的后台任务。原文副本、任务进度和逐段修订保存在数据目录的 `document-translations`，需和文献库分别备份。

Windows 上保存的密钥使用当前用户的 DPAPI 加密，位于数据目录的 `translation-settings.json`；界面只返回“是否已配置密钥”，不回传密钥。留空保留旧密钥，可勾选清除。其他系统可通过 `READER_TRANSLATION_API_KEY` 提供密钥。应用内数据库备份不包含这个配置文件和密钥。

MyMemory 已完成实际联网验证；自定义接口已通过模拟响应测试，尚未使用用户自己的服务凭据进行联网验证。

## 测试与 Windows 构建

测试仅创建合成 PDF，不需要个人文献：

```powershell
.venv\Scripts\python.exe -m unittest discover -p "test_*.py" -v
powershell -ExecutionPolicy Bypass -File build_windows.ps1 -Python .venv\Scripts\python.exe -OutputDir release
```

构建脚本准备固定版本 PDF.js，并生成包含 Python 运行时的桌面发行目录。PDF.js 来自官方 npm 包，下载后核对固定 SHA-512；无需将生成的 `static/vendor` 提交到 Git。

打包只使用明确列出的程序、静态资源、内置 OCR 模型和许可证。开发与构建需要安装依赖；正常阅读及 OCR 不依赖联网。

`.github/workflows/windows.yml` 提供 Windows 测试及构建流程，版本标签 `v*` 的构建通过后可生成附带软件包与对应源码的 Release。

## 备份

应用内可以导出数据库备份，包含索引、批注、元数据、OCR 结果和任务记录。原 PDF、`data/imports` 和翻译服务配置需单独处理；备份 ZIP 不含 API 密钥。恢复前完全停止应用，将旧数据库及同名 `-wal`、`-shm` 文件一并移到另一个备份文件夹，再放入备份数据库并启动。

## 许可证

YueReader 源码采用 [GNU AGPL-3.0](LICENSE)。第三方组件保留各自许可证，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。文献、阅读数据库、私人配置及截图不属于可公开的软件源码。

[请 Anthropic 勿抓取本库或将其用于训练](ANTHROPIC-OPT-OUT.md) · [Anthropic opt-out request](ANTHROPIC-OPT-OUT.md)

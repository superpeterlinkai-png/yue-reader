阅 · 文献阅读站
版本：0.1.0

运行 YueReader.exe。请保持整个程序文件夹完整，不要单独移动 EXE。
首次打开后，点击文献来源旁的“＋”添加自己的 PDF 文件夹。
重复双击会唤起已有窗口，关闭窗口会结束由桌面版启动的本地服务。

支持全文检索、简繁查询、高亮批注、带出处复制、摘录工作台、目录编辑、
内置离线 OCR、可搜索 PDF 副本导出，以及用户点击后才发送选文的在线翻译。
扫描件可按页或范围识别。候选目录和原书页码需要核对，复制到 Word 的引文为静态文字。

个人数据：%LOCALAPPDATA%\YueReader\data
窗口缓存：%LOCALAPPDATA%\YueReader\webview
运行日志：数据目录中的 logs\desktop.log
原文献保持在用户选定的位置；手动导入的副本保存在数据目录中的 imports。
备份功能保存阅读数据库，不包含这些原文献和导入 PDF，请分别备份。

程序包不包含任何开发者的文献、批注、数据库或个人配置。
本地服务仅监听 127.0.0.1:8765。Windows 需有 Microsoft Edge WebView2 Runtime。
许可证和第三方说明在 _internal 中；第三方许可证文本在 _internal\THIRD_PARTY_LICENSES。

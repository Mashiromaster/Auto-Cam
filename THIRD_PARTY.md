# Sources and dependencies

本项目自主实现工作台、相机执行器、照片库、确定性调色和原生 DSH 插件；没有复制下列参考仓库的产品源码。

- [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness): official SDK and Cordis plugin runtime, pinned to `@deepseek-ai/dsh-sdk-client` 0.2.2-rc.1; MIT. See installed package licenses for transitive dependencies.
- [gphoto2](https://github.com/gphoto/gphoto2): external CLI camera driver, GPL-2.0-or-later. [libgphoto2](https://github.com/gphoto/libgphoto2): LGPL-2.1-or-later. Installed separately; invoked without a shell.
- [Camera Autopilot](https://github.com/zohartito/camera-autopilot): architecture reference for capture/review and native camera evidence; AGPL-3.0-or-later. Its hardware results are not claimed as this project's results.
- [sonycam](https://github.com/talayolabs/sonycam): reference for JSON CLI control and camera capability boundaries. No repository license was found during the research; no source was copied or vendored. Optional adapter calls a separately installed executable and requires the user to review its terms.
- [Sony Camera Remote SDK](https://support.d-imaging.sony.co.jp/app/sdk/en/): optional proprietary SDK dependency of sonycam; not bundled or downloaded by this project.
- FastAPI, Uvicorn, Pillow, NumPy, python-multipart, httpx and yaml retain their respective package licenses.

Reference image matching uses bounded channel mean/variance matching plus deterministic tone transforms. It does not claim to reproduce a reference image's composition, subject or lighting, and does not train a personalized model.

# Sony Cam Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 实现可操作 Sony 相机、理解拍摄意图、回看并处理照片的本地 DSH 摄影工作台。

**Architecture:** Python 相机服务串行控制 USB 设备，Node 官方 DSH SDK 加载原生摄影插件。浏览器与插件共用 API 和照片状态。

**Tech Stack:** Python 3.12+、FastAPI、Pillow/NumPy、gphoto2、Node 24.9+、DSH SDK。

**Spec:** ../specs/2026-12-08-sony-agent-design.md

## Global Constraints

- 默认真实设备，不自动降级为演示。
- 未知拍摄结果不自动重复快门。
- 原片保留；凭据不写入仓库；无硬件时不报告实体运镜成功。

## Review Focus

- USB 被占用、断连、预览超时，返回可操作错误且不触发快门。
- 相机只读参数和非法选项，写入前拒绝并读回验证。
- RAW/JPEG 多文件下载及快门超时，不丢失原片或盲目重拍。
- 用户上传文件和文件路径，限制类型、大小及路径范围。
- DSH 鉴权、模型失败和工具事件，保留真实失败状态。

## Tasks

- [x] 相机适配器：`sony_agent/camera.py`，真实 gphoto2、可选 sonycam、显式 demo；测试解析、参数与失败。
- [x] 照片与风格：`sony_agent/library.py`、`imaging.py`，本地归档、参考图、评分、调色和偏好；测试原图保留与路径隔离。
- [x] API 与拍摄流程：`sony_agent/app.py`、`agent.py`，串行执行、会话事件、任务和取消；API 集成测试。
- [x] DSH：`dsh/sony-plugin.mjs`、`dsh/worker.mjs`、profile 补丁，原生工具和官方 SDK 驱动；工具注册及真实启动验证。
- [x] 工作台：`sony_agent/static/`，预览、调参、照片库、参考图库、对话；浏览器验收。
- [x] 启动脚本、README、来源与许可证说明；记录真机和模型验证结果。

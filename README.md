# 源码驱动的项目理解与需求工作台

一期工作台。用 Git 地址和凭证读取源码，识别启动依赖和第三方接口，再按需求给出分析、拆分、方案、工时、流程图和可追溯文档。

## 启动

在 Cursor 中启动时，先设置当前模型名称：

```powershell
$env:REQ_LAUNCH_TOOL = "cursor"
$env:REQ_LAUNCH_MODEL = "Grok 4.7"
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

浏览器打开 http://127.0.0.1:5173 ，账号 `admin` / `admin123`。

系统能识别 Cursor 当前模型名称。真正调用模型前，需要在模型配置中补齐 OpenAI 兼容接口地址和凭证。没有可调用模型时，索引、依赖和接口清单仍可使用，需求分析和工时停在待确认。

## 部署约定

正式环境使用 PostgreSQL 16 + pgvector 和 Redis，见 `docker-compose.yml`。本机未安装 PostgreSQL 时，默认使用 `data/workbench.db`，便于先完成试点。通过 `DATABASE_URL` 切换数据库。

## 初始账号

- 管理员：admin / admin123

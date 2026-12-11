# 手绘图转写

来源是 BOOX 笔记导出的一页 PDF。图本身是矢量笔迹（Ink）加上逐字 FreeText，不是嵌入的 SVG，也没有可检索的整段文字。下面两张图按原图的左右两块转写，文字尽量保持手写原句。

对照现有 `hbm-monitor` 配置，顶部四个公网地址就是这四台机器：

| 手绘 | 公网地址 | 主机 |
|---|---|---|
| master | 115.120.90.25 | hwb25 |
| worker | 115.120.85.137 | hwb137 |
| worker | 115.120.47.8 | hwb8 |
| worker | 115.120.117.12 | hwb12 |

有一处需要你确认：Harness 最后一行主机名，笔画挤在一起，看起来像 `hwb127`。同一张图的 worker 地址里没有 127，剩下的那台是 `115.120.85.137`（hwb137）。图里先写成 hwb137，并标了这处存疑。`hwb` 的 w 写得很像 u。

★ 是原图上的星号，表示作者标过重点。

## 左：集群、NPU Monitor、仓库、DeepSeek Harness

```mermaid
flowchart TB
  subgraph cluster["集群"]
    direction LR
    master["master<br/>115.120.90.25<br/>hwb25"]
    workers["worker<br/>115.120.85.137 · hwb137<br/>115.120.47.8 · hwb8<br/>115.120.117.12 · hwb12"]
  end

  subgraph npu["NPU Monitor"]
    dcmi["DcMI 采集脚本"]
    sql["SQLiteDB<br/>占用率数据"]
    npuWeb["Web Server ★<br/>现存，但可能需要重构"]
    mcp["MCP Server ★"]
    tools["tool list<br/>get_free_npu(timeout, continuous) ★ 必须有<br/>get_statistic(timeinterval)<br/>… 还有一些，留着和其他人或与 AI 一起想"]
    dcmi -->|"每分钟 1 次"| sql
    sql --> npuWeb
    sql --> mcp
    mcp --> tools
  end

  subgraph pages["Web Pages"]
    hbmPage["HBM 监控页<br/>现存，可能需调整"]
    lmcatPage["lmcat 统计看台"]
    oneSite["一个网站，多个页面"]
    hbmPage --- oneSite
    lmcatPage --- oneSite
  end

  subgraph repos["GitHub Repos"]
    direction LR
    lmc["LMCache"]
    lmca["LMCache-Ascend"]
    future["and Other Repos<br/>Maybe in the future"]
  end

  subgraph harness["DeepSeek Harness"]
    super["dsh-session-superagent"]
    main["main session"]
    super -->|"event evoke"| main
    main --> ws25["worker-session"]
    main --> ws8["worker-session"]
    main --> ws12["worker-session"]
    main --> wsLast["worker-session"]
    ws25 -->|"dsh-remote"| box25["hwb25<br/>container on hwb25"]
    ws8 --> box8["hwb8<br/>or docker container on it"]
    ws12 --> box12["hwb12<br/>or docker container on it"]
    wsLast --> boxLast["hwb137<br/>or docker container on it<br/>手写数字挤在一起，也可能是 127"]
  end

  npuWeb --> hbmPage
  tools -->|"查询空闲环境"| main
  repos -->|"issue / PR"| harness
  lmcatPage -.-> lmcatWeb["lmcat Web Server<br/>见右侧框架"]
```

`lmcatWeb` 在下一张图里。原图用一条线把「lmcat 统计看台」接到右侧框架的 Web Server。

hwb25 和其他三台写法不一样：只有 hwb25 标了 `dsh-remote`，并指向「container on hwb25」。hwb8、hwb12、hwb137 写的是「or docker container on it」，容器是可选跑法，不是单独一条 remote。

## 右：lmcat 预置测试框架

```mermaid
flowchart TB
  subgraph framework["lmcat 预置测试框架"]
    lmcatWeb["Web Server<br/>现存，但可能需要重构"]
    db["SQLite DB<br/>逐组合存放测试数据"]
    lmcatMcp["MCP Server<br/>Agent Runtime 通过此 MCP Server 管理 YAMLs<br/>tool list：还没想好，大致是这样"]
    cron["Cron Job<br/>git pull 新代码，查看是否有增量提交<br/>如果有增量提交，对每个提交跑一次<br/>Daily YAML List 中的测试"]

    lmcatWeb <-->|"数据"| db
    lmcatMcp --> yamls
    cron --> daily

    subgraph yamls["YAMLS = 环境变量 + 命令 + 参数组合"]
      modelNote["目前是这么建模<br/>后续如果看护的测试用例太多、覆盖不到，可以考虑更改建模<br/>比如也可以直接存脚本"]

      subgraph vllm["vLLM 系列（vllm bench）"]
        v1["参数组合 1.yaml"]
        v2["参数组合 2.yaml"]
        vnote["不同参数组合有不同的测试目的"]
      end

      subgraph sglang["SGLang 系列（如果有，我没看过）"]
        b1["benchmark 1<br/>参数组合 1.yaml<br/>参数组合 2.yaml"]
        b2["benchmark 2<br/>参数组合 1.yaml<br/>参数组合 2.yaml"]
      end

      subgraph official["LMCache 官方"]
        mrqa["multi-round-qa<br/>参数组合 1.yaml<br/>参数组合 2.yaml"]
        mdqa["multi-doc-qa<br/>参数组合 1.yaml<br/>参数组合 2.yaml"]
      end

      more["还有更多种测试，逐步引入，例如 lm-eval"]
    end

    daily["维护一个 Daily YAMLs List<br/>这些是 lmcat 框架每次要跑的"]
  end
```

原图没有把 Harness 的 worker-session 画进这个框架，也没有画出 Cron 和各台 NPU 之间的箭头。这两张图在纸上是并排的两块，只通过「lmcat 统计看台 ↔ Web Server」连在一起。

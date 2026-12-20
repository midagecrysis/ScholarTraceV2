# ScholarTraceV2

本地运行的学术引用调查智能体。从学者姓名、机构、主页和 ORCID 定位作者，筛选代表作，追踪后续论文中对具体工作的使用和评价。

## 快速启动

使用 Python 3.11，在项目目录运行以下命令。

```bash
conda create -n scholartrace python=3.11 -y
conda activate scholartrace
python -m pip install -r requirements.txt
python app.py
```

浏览器访问 [本地界面](http://127.0.0.1:8791/)。运行 `python app.py --no-browser` 可关闭自动打开浏览器的行为。

文献检索和身份核查默认通过 HTTP 代理 `127.0.0.1:7897`。启动前请确认代理可用，其他环境可修改 `scholar.py` 中的 `PROXY`。OpenAlex 密钥可通过环境变量 `OPENALEX_API_KEY` 提供。

## 使用流程

1. 输入姓名和至少一项身份线索，设置时间范围、代表作数量、有效引文目标与检索预算，确认候选作者。
2. 默认按固定规则选篇。也可让模型从前 25 篇中选取，结果可能变化。
3. 默认按署名引用者的最高荣誉分排序，同分优先高被引论文。无法定位到 PDF 引文的候选会被跳过，直至达到目标、候选耗尽或检索预算用完。
4. 打开报告，核对短引、页码和版本。荣誉记录只用于排序，共同署名不能作为个人评价的依据。未查到荣誉不等于没有荣誉。

## 可选模型服务

在本地页面填写兼容 Chat Completions 的 HTTPS Base URL、API Key 和模型名。默认服务为 `https://models.sjtu.edu.cn/api/v1`，模型为 `deepseek-chat`。模型请求直连，使用独立预算。启用后，相关论文信息、引用语境和部分作者信息会发送至所选服务。测试连接会实际调用模型。密钥留空时仅提取证据，不进行模型判读。

## 输出与验证

每次调查写入 `runs/<运行编号>/`，包括中文报告 `report.html`、证据表 `evidence.json`、决策记录 `decisions.json`、完整数据 `result.json` 和发表记录 `works.csv`。调查结果和本地荣誉缓存默认不提交到 Git。

运行 `python -m unittest discover -v` 执行离线测试。外部数据库覆盖范围、开放全文可用性、PDF 排版和请求预算都会影响召回率。

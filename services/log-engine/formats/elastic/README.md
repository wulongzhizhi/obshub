# 内置解析格式来源

此目录采用 Elastic Logstash Patterns Core 的 legacy Grok 规则。来源版本为 [74a4098582d3331a2b9b18c04d2446f2c0efb648](https://github.com/logstash-plugins/logstash-patterns-core/tree/74a4098582d3331a2b9b18c04d2446f2c0efb648)。上游许可和通知随附于同目录 LICENSE、NOTICE.TXT。

definitions.json 收录所选规则及其依赖。catalog.json 给出各格式的来源族、用途及行级表达式。部分表达式补入设备消息前缀、时间前缀或余下的消息，以匹配完整日志行。字段名中的连字符转为下划线。平台保留原始行，命名捕获进入 fields。各来源自身的时间保留在其捕获字段内。

samples.json 包含每种格式的正样本、破损/不匹配样本及回归核对字段。通常正样本来自上游 spec/patterns；来源为 local format example 的 Nagios 正样本依据对应格式在本地构造。样本用于格式验收，未连接其厂商设备。超出 8192 字符的行和超过 25 毫秒匹配时间的行会返回错误。

实际格式列表支持从本应用的解析模板页面查看，也可由已获页面权限的账号读取 /rd/templates/presets。自有用户输入只可选择已打包名称。此目录无运行时联网或下载。

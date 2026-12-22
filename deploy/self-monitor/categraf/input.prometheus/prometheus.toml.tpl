interval = 15

[[instances]]
urls = ["${OBSHUB_SSL_METRICS_URL}"]
labels = { service = "obshub-ssl-monitor" }

[[instances]]
urls = ["${OBSHUB_VM_METRICS_URL}"]
labels = { service = "victoriametrics" }

[[instances]]
urls = ["${OBSHUB_N9E_METRICS_URL}"]
labels = { service = "obshub-n9e" }

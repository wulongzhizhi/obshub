[global]
hostname = "${CATEGRAF_HOSTNAME}"
omit_hostname = false
interval = 15

[writer_opt]
batch = 2000
chan_size = 10000

[[writers]]
url = "${YXL_VM_WRITE_URL}"
basic_auth_user = "${OBSHUB_VM_USER}"
basic_auth_pass = "${OBSHUB_VM_PASS}"
ignore_hostname = false

[heartbeat]
enable = true
url = "${N9E_HEARTBEAT_URL}"
interval = 10

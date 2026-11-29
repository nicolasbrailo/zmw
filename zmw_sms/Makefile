include ../common.mk

rebuild_deps: pipenv_rebuild_deps_base
	pipenv install -e "$(shell readlink -f "$(PWD)/../zext_libs/PyTelegramBot")"
	pipenv install requests
	pipenv install flask

test_send_text:
	mosquitto_pub -t 'zmw_sms/send_text' -m '{"msg": "Hola", "msg_source": "mosquitto", "msg_reason": "test"}'

test_send_photo:
	mosquitto_pub -t 'zmw_sms/send_photo' -m '{"path": "/home/batman/nvrish/cam_snaps/doorbell/doorbell_snap.jpg", "msg": "Hola", "msg_source": "mosquitto", "msg_reason": "test"}'

test_reg_cmds:
	mosquitto_pub -t 'zmw_sms/register_command' -m '{"cmd": "mqtt_ping", "descr": "Test mqtt proxy"}'

test_listen:
	mosquitto_sub -v -h 127.0.0.1 -t 'zmw_sms/#'

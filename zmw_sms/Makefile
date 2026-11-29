include ../common.mk

rebuild_deps: pipenv_rebuild_deps_base
	pipenv install -e "$(shell readlink -f "$(PWD)/../zext_libs/PyTelegramBot")"
	pipenv install requests
	pipenv install flask
	pipenv install deltachat-rpc-client deltachat-rpc-server

test_send_text:
	mosquitto_pub -t 'zmw_sms/send_text' -m '{"msg": "Hola", "msg_source": "mosquitto", "msg_reason": "test"}'

test_send_photo:
	mosquitto_pub -t 'zmw_sms/send_photo' -m '{"path": "/home/batman/nvrish/cam_snaps/doorbell/doorbell_snap.jpg", "msg": "Hola", "msg_source": "mosquitto", "msg_reason": "test"}'

test_reg_cmds:
	mosquitto_pub -t 'zmw_sms/register_command' -m '{"cmd": "mqtt_ping", "descr": "Test mqtt proxy"}'

test_listen:
	mosquitto_sub -v -h 127.0.0.1 -t 'zmw_sms/#'

# Prints the credentials for config.json's deltachat section, from a Delta Chat profile backup (made in the app: Settings,
# Chats and media, Export backup; with no passphrase, the database in it isn't encrypted). Needs tar, sqlite3, xxd, base64
DCHAT_BACKUP ?= $(HOME)/Downloads/dchat.tar
print_dchat_creds:
	@set -e; tmp=$$(mktemp -d); trap 'rm -rf "$$tmp"' EXIT; \
	tar -xf "$(DCHAT_BACKUP)" -C "$$tmp" dc_database_backup.sqlite; \
	db="$$tmp/dc_database_backup.sqlite"; \
	echo "\"addr\": \"$$(sqlite3 "$$db" "SELECT addr FROM transports ORDER BY id LIMIT 1")\","; \
	echo "\"password\": \"$$(sqlite3 "$$db" "SELECT json_extract(configured_param, '$$.imap_password') FROM transports \
		WHERE json_extract(configured_param, '$$.imap_password') <> '' ORDER BY id LIMIT 1")\","; \
	echo "\"private_key_b64\": \"$$(sqlite3 "$$db" "SELECT hex(private_key) FROM keypairs \
		WHERE id = (SELECT value FROM config WHERE keyname = 'key_id')" | xxd -r -p | base64 -w0)\""

include ../common.mk

rebuild_deps: pipenv_rebuild_deps_base
	pipenv install websocket-client

test_listen:
	mosquitto_sub -v -h 127.0.0.1 -t 'zmw_tv/#'

# Ask the service to list the apps installed in a TV: the list shows up in the service's logs, not here
# Usage: make test_list_apps TV=<tv alias>
test_list_apps:
	mosquitto_pub -h 127.0.0.1 -t zmw_tv/ls_apps -m '{"tv": "TVRoom"}'


include ../common.mk

rebuild_deps: pipenv_rebuild_deps_base
	pipenv install websocket-client

test_listen:
	mosquitto_sub -v -h 127.0.0.1 -t 'zmw_tv/#'


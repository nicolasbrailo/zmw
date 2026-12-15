include ../common.mk

rebuild_deps: pipenv_rebuild_deps_base

# The broker the Portals use (config.json's "homeboard"), and a device on it
HB_BROKER ?= -h 10.0.0.10 -p 4500
HB ?= portaloft-portal

# What a device is sent, and what it says it made of it
test_listen_device:
	mosquitto_sub -v $(HB_BROKER) -t '$(HB)/config' -t '$(HB)/state'


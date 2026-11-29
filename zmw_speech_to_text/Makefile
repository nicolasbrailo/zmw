include ../common.mk

test_listen:
	mosquitto_sub -h localhost -p 1883 -v -t 'zmw_speech_to_text/transcription' -t 'zmw_speech_to_text/transcription_failed'

test_transcribe:
	mosquitto_pub -h localhost -p 1883 -t 'zmw_speech_to_text/transcribe' -m "{\"wav_path\": \"/home/batman/run/baticasa/tmp/zmw_homeboard_wakeword/tmpkkdi2c99.trigger.wav\", \"source\": \"debug/$USER\", \"req_id\": \"test-1\"}"

rebuild_deps: pipenv_rebuild_deps_base
	pipenv install sherpa-onnx av numpy

# The service only loads its model from disk (it never downloads): this puts it in the service's run dir. Skipped if
# it's already there. The model is fixed (stt.py's _MODEL): keep both in sync
STT_MODEL = sherpa-onnx-nemo-canary-180m-flash-en-es-de-fr-int8
STT_MODEL_DIR = /home/$(USER)/run/baticasa/$(notdir $(CURDIR))/stt_model

.PHONY: download_model
download_model: $(STT_MODEL_DIR)/$(STT_MODEL)

$(STT_MODEL_DIR)/$(STT_MODEL):
	@# Extracted next to the final dir and then moved in, so a failed download doesn't leave a partial model
	rm -rf "$(STT_MODEL_DIR)/.download"
	mkdir -p "$(STT_MODEL_DIR)/.download"
	curl -fL --progress-bar "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$(STT_MODEL).tar.bz2" \
		| tar xj -C "$(STT_MODEL_DIR)/.download"
	mv "$(STT_MODEL_DIR)/.download/$(STT_MODEL)" "$(STT_MODEL_DIR)/"
	rm -rf "$(STT_MODEL_DIR)/.download"

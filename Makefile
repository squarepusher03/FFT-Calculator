# FFTCalculator installer tasks. From this folder in WSL or Git Bash:
#   make installer | make install | make uninstall | make check | make check-all | make clean      (make alone lists them)
# In cmd or PowerShell, without make: make.cmd <target>   (PowerShell: .\make <target>)
# The work is in installer/make.py, run by the Windows venv's Python; another venv: make installer VENV=D:/x/.venv

VENV ?= ../.venv
PY = $(VENV)/Scripts/python.exe
ifeq ($(wildcard $(PY)),)
$(error No Python at $(PY). Point VENV at the Windows venv, e.g.  make installer VENV=/mnt/c/path/to/.venv)
endif
RUN = $(PY) -I -X utf8 installer/make.py

.PHONY: help installer install uninstall check check-all clean
help:
	@$(RUN) help
installer:
	@$(RUN) installer
install:
	@$(RUN) install
uninstall:
	@$(RUN) uninstall
check:
	@$(RUN) check
check-all:
	@$(RUN) check-all $(if $(VISIBLE),--visible)
clean:
	@$(RUN) clean

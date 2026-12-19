# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Serafino Christian (Faghy) <fag@faghy.it>
# Makefile for Creamware / Sonic Core Pulsar 2 Linux ALSA Driver

obj-m += snd-pulsar.o
snd-pulsar-objs := pulsar_core.o pulsar_pcm.o pulsar_hwdep.o pulsar_dsp.o pulsar_mixer.o pulsar_delay.o

KDIR ?= /lib/modules/$(shell uname -r)/build
PWD := $(shell pwd)

default:
	$(MAKE) -C $(KDIR) M=$(PWD) modules

clean:
	$(MAKE) -C $(KDIR) M=$(PWD) clean

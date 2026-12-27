# PS5 payload: leonida1423d.elf (on-console Leonida Menu 14.23 rebase daemon)
#
#   make                      -> leonida1423d.elf   (needs PS5_PAYLOAD_SDK, default /opt/ps5-payload-sdk)
#   make test                 -> host build of the plan-engine test (needs host gcc/cc)
#
PS5_HOST ?= ps5
PS5_PORT ?= 9021
PS5_PAYLOAD_SDK ?= /opt/ps5-payload-sdk
include $(PS5_PAYLOAD_SDK)/toolchain/prospero.mk

ELF := leonida1423d.elf
CFLAGS := -Wall -O2
SRCS := daemon.c plan_apply.c sha256.c
HDRS := plan_apply.h sha256.h plan_data.h

all: $(ELF)

$(ELF): $(SRCS) $(HDRS)
	$(CC) $(CFLAGS) -o $@ $(SRCS)

test: test_plan_apply.c plan_apply.c sha256.c plan_apply.h sha256.h plan_data.h
	$(CC) -O2 -Wall -o test_plan_apply test_plan_apply.c plan_apply.c sha256.c
	./test_plan_apply --selftest

clean:
	rm -f $(ELF) test_plan_apply *.o

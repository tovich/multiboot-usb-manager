# MultiBoot USB Manager — top-level build. See docs/BUILD.md.
OUT ?= $(CURDIR)/out
export OUT
export MBUSB_SB_KEY

.PHONY: all fetch grub wimboot payload image test-unit test-vm test-vm-quick test-iso fetch-isos clean

all: payload

fetch:
	./third_party/fetch.sh

grub:
	./build/build-grub.sh

wimboot:
	./build/build-wimboot.sh

payload: $(OUT)/grub/x86_64-efi/mbusb.mod $(OUT)/windows/wimboot
	./build/build-payload.sh

$(OUT)/windows/wimboot:
	./build/build-wimboot.sh

$(OUT)/grub/x86_64-efi/mbusb.mod:
	./build/build-grub.sh

# Test image with fixtures: make image SCHEME=gpt FS=ntfs
SCHEME ?= mbr
FS ?= exfat
image: payload
	./tests/vm/build-image.sh $(OUT)/mbusb-$(SCHEME)-$(FS).img $(SCHEME) $(FS) 512M

test-unit:
	cd manager && python3 -m pytest -q tests

test-vm: payload
	python3 tests/vm/test_menu.py

test-vm-quick: payload
	python3 tests/vm/test_menu.py --quick

# Real ISO boot tests (stage 3): images from tests/isos.lock in $(ISO_DIR).
ISO_DIR ?= /root/mbusb-build/iso
export ISO_DIR
fetch-isos:
	./tests/fetch-isos.sh

test-iso: payload
	python3 tests/vm/test_iso.py

clean:
	rm -rf $(OUT)

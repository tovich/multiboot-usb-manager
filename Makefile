# MultiBoot USB Manager — top-level build. See docs/BUILD.md.
OUT ?= $(CURDIR)/out
export OUT

.PHONY: all fetch grub payload image test-unit test-vm test-vm-quick clean

all: payload

fetch:
	./third_party/fetch.sh

grub:
	./build/build-grub.sh

payload: $(OUT)/grub/x86_64-efi/mbusb.mod
	./build/build-payload.sh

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

clean:
	rm -rf $(OUT)

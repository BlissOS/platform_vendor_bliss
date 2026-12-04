# Bliss ROM Version Configuration
#
# External variables (set by build system or manually):
#   BLISS_BUILD         - Device codename
#   BLISS_BUILDTYPE     - Build type (OFFICIAL, COMMUNITY, etc.) - defaults to UNOFFICIAL
#   BLISS_BUILD_VARIANT - Build variant (vanilla, gapps, etc.) - defaults to vanilla
#   BLISS_OTA_CHANNEL   - Optional OTA channel / build codename (e.g. DesktopAlpha);
#                         inserted into ISO/zip names and ro.bliss.ota.channel

BLISS_VERSION_MAJOR := 20
BLISS_VERSION_MINOR := 2
BLISS_CODENAME := Xylobium
BLISS_PROJECT := BlissOS

# Bliss Android Version
BLISS_VERSION_STATIC := 17.0

# Set Bliss Build Variant
BLISS_BUILD_VARIANT ?= vanilla

# Set to Unofficial if no buildtype is set
BLISS_BUILDTYPE ?= UNOFFICIAL

TARGET_PRODUCT_SHORT := $(subst bliss_,,$(BLISS_BUILDTYPE))

VERSION := $(BLISS_VERSION_MAJOR).$(BLISS_VERSION_MINOR)

# Optional channel token for filename (from blissify --codename / --ota-channel).
BLISS_OTA_CHANNEL_SAFE := $(strip $(BLISS_OTA_CHANNEL))
ifeq ($(BLISS_OTA_CHANNEL_SAFE),)
BLISS_BUILD_CHANNEL_SUFFIX :=
else
BLISS_BUILD_CHANNEL_SUFFIX := -$(BLISS_OTA_CHANNEL_SAFE)
endif

# Date+hour so multiple builds the same day do not collide (ISO/zip/images/).
# e.g. Bliss-v20.2-x86_64_tablet-OFFICIAL-vanilla-DesktopAlpha-2026120415
BLISS_BUILD_TIMESTAMP := $(shell date +%Y%m%d%H)

# Set BLISS build zip name (aaropa rewrites Bliss- → BlissOS- for the ISO)
BLISS_BUILD_ZIP := Bliss-v$(VERSION)-$(BLISS_BUILD)-$(BLISS_BUILDTYPE)-$(BLISS_BUILD_VARIANT)$(BLISS_BUILD_CHANNEL_SUFFIX)-$(BLISS_BUILD_TIMESTAMP)

BLISS_DEVICE := $(BLISS_BUILD)
BLISS_VERSION := $(VERSION)
BLISS_DISPLAY_BUILDTYPE := $(BLISS_BUILDTYPE)
BLISS_FINGERPRINT := Bliss/$(VERSION)/$(TARGET_PRODUCT_SHORT)/$(BLISS_BUILD_TIMESTAMP)
BLISS_BUILD_VERSION := $(BLISS_BUILD_ZIP)

# Build fingerprint
ifneq ($(BUILD_FINGERPRINT),)
PRODUCT_SYSTEM_DEFAULT_PROPERTIES += \
    ro.build.fingerprint=$(BUILD_FINGERPRINT)
endif

# Bliss version properties
PRODUCT_PRODUCT_PROPERTIES += \
    ro.bliss.project=$(BLISS_PROJECT) \
    ro.bliss.codename=$(BLISS_CODENAME) \
    ro.bliss.device=$(BLISS_DEVICE) \
    ro.bliss.version=$(BLISS_VERSION) \
    ro.bliss.build.status=$(BLISS_BUILDTYPE) \
    ro.bliss.fingerprint=$(BLISS_FINGERPRINT) \
    ro.bliss.static.version=$(BLISS_VERSION_STATIC) \
    ro.bliss.build.variant=$(BLISS_BUILD_VARIANT) \
    ro.bliss.build.timestamp=$(BLISS_BUILD_TIMESTAMP) \
    ro.bliss.build=$(BLISS_BUILD_ZIP)

#!/system/bin/sh
# Magisk runs this before SurfaceFlinger starts. -n avoids property-service boot deadlocks.
#
# On a phone that draws through Vulkan (Windows: GuestAngle, so OpenGL ES is ANGLE on the emulator's Vulkan),
# SurfaceFlinger's RenderEngine composites on Vulkan too instead of the image's default, SkiaGL over ANGLE.
# On SkiaGL over ANGLE, a video frame (YUV, AHardwareBuffer format 35) that RenderEngine must draw itself
# sometimes cannot be imported as an EGL image ("Could not create EGL image, err = 0x300c"); RenderEngine then
# aborts ("Failed to create a valid texture ... format:35"), SurfaceFlinger dies, and Android restarts zygote
# and the system server. Seen twice on a phone that had run 17 h and 28 h (2026-12-12, 2026-12-15), each time
# while an app played a video. SkiaVK imports the buffer through Vulkan directly, without ANGLE's EGL image.
#
# Phones started with `-feature -Vulkan` (Mac, Linux) keep the image's default: SkiaVK needs the guest's Vulkan.
if [ "$(getprop ro.hardware.egl)" = "angle" ] && [ -n "$(getprop ro.hardware.vulkan)" ]; then
    resetprop -n debug.renderengine.backend skiavkthreaded
fi

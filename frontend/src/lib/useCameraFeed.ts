import { useEffect, useRef, useState } from "react";
import { api } from "../api";

/** What the phone's camera shows (backend/app/gateway/camera.py): a photo, or the user's camera or screen, live. */
export type CameraKind = "photo" | "camera" | "screen";
type Live = "camera" | "screen";

const LIVE_SIDE = 1280; // the longest side of a live frame
const PHOTO_SIDE = 2000;
const LIVE_FPS = 10; // at most: the next frame is sent when the phone has taken the last
const MISSES = 3; // frames in a row the phone may refuse before the view stops

/** Whether this browser can share its screen: phones cannot. */
export const canShareScreen = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getDisplayMedia;
export const canUseCamera = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

/** `source` as a JPEG no longer than `side` on its longest side, base64. */
function jpeg(source: CanvasImageSource, width: number, height: number, side: number, quality: number, canvas: HTMLCanvasElement) {
  const scale = Math.min(1, side / Math.max(width, height));
  canvas.width = Math.max(2, Math.round(width * scale));
  canvas.height = Math.max(2, Math.round(height * scale));
  canvas.getContext("2d")!.drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", quality).split(",")[1];
}

/**
 * The phone view's camera buttons. The phone has no lens: what its apps see through the camera is what is put on it
 * here. A photo stays until it is replaced or removed. The user's camera or screen is sent frame by frame while this
 * view is open; when it closes, or the browser's own "stop sharing" is pressed, it comes off.
 */
export function useCameraFeed(deviceId: string | undefined, onError: (message: string) => void) {
  const [live, setLive] = useState<Live | null>(null);
  const [starting, setStarting] = useState(false);
  const end = useRef<(takeOff: boolean) => void>(() => {});
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const path = `/devices/${deviceId}/camera`;

  useEffect(() => () => end.current(true), [deviceId]);

  function sheet() {
    return (canvas.current ??= document.createElement("canvas"));
  }

  async function start(kind: Live) {
    if (!deviceId || starting) return;
    setStarting(true);
    try {
      end.current(false);
      const media = navigator.mediaDevices;
      const stream = kind === "camera"
        ? await media.getUserMedia({ audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } } })
        : await media.getDisplayMedia({ audio: false, video: { frameRate: LIVE_FPS } });
      const video = document.createElement("video");
      video.muted = true;
      video.playsInline = true;
      video.srcObject = stream;
      await video.play();
      let on = true;
      end.current = (takeOff) => {
        if (!on) return;
        on = false;
        stream.getTracks().forEach((track) => track.stop());
        video.srcObject = null;
        setLive(null);
        end.current = () => {};
        if (takeOff) api(path, "DELETE").catch(() => {});
      };
      const stop = end.current;
      stream.getVideoTracks()[0]?.addEventListener("ended", () => stop(true));
      setLive(kind);
      (async () => {
        let missed = 0;
        while (on) {
          const began = performance.now();
          if (video.videoWidth) {
            try {
              await api(path, "PUT", { kind, picture: jpeg(video, video.videoWidth, video.videoHeight, LIVE_SIDE, 0.7, sheet()) });
              missed = 0;
            } catch (e) {
              if (on && ++missed >= MISSES) {
                onError((e as Error).message);
                stop(true);
              }
            }
          }
          await new Promise((resolve) => setTimeout(resolve, Math.max(0, 1000 / LIVE_FPS - (performance.now() - began))));
        }
      })();
    } catch (e) {
      // The user closing the browser's own question is an answer, not a failure.
      if ((e as Error).name !== "NotAllowedError" && (e as Error).name !== "AbortError") onError((e as Error).message);
      else if (kind === "camera" && (e as Error).name === "NotAllowedError") onError("Allow the camera for penrose to use it as the phone’s camera.");
    } finally {
      setStarting(false);
    }
  }

  async function photo(file: File) {
    if (!deviceId) return;
    try {
      end.current(false);
      const picture = await createImageBitmap(file, { imageOrientation: "from-image" });
      try {
        await api(path, "PUT", { kind: "photo", picture: jpeg(picture, picture.width, picture.height, PHOTO_SIDE, 0.9, sheet()) });
      } finally {
        picture.close();
      }
    } catch (e) {
      onError((e as Error).message || "That picture could not be read.");
    }
  }

  async function clear() {
    if (!deviceId) return;
    end.current(false);
    await api(path, "DELETE").catch((e) => onError((e as Error).message));
  }

  return { live, starting, start, stop: () => end.current(true), photo, clear };
}

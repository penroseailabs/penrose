import { useEffect, useState } from "react";
import { createComponentImplementation } from "@a2ui/react";
import { ImageApi } from "@a2ui/web_core/catalogs/basic/v1";
import { usePicture } from "./Rich";
import { loadPreview } from "./LinkCard";

/**
 * A surface's `Image`, drawn by the app instead of the catalog's own `<img src=url>`.
 *
 * A picture loads without a tap, so its address is never one the model wrote: a page could have told the model to
 * write an address that carries something from the chat away. The window shows only
 *  - the run's own pictures (`/api/runs/.../images/N`: the backend turns `image:N` into one, runtime/pictures.py), or
 *  - for the address of a web page, that page's preview picture, which the computer reads (backend/app/linkpreview.py,
 *    public addresses only) and hands back as a data: URL, as a link card's picture is.
 * Anything else (a picture's own address on some site, a half-written address) shows nothing.
 */

type Props = { url?: string; description?: string; fit?: string; variant?: string };

const FIT: Record<string, string> = { contain: "contain", cover: "cover", fill: "fill", none: "none", scaleDown: "scale-down" };
const web = (url: string) => /^https?:\/\/[^\s]+$/i.test(url);

/** The page's preview picture as a data: URL; `undefined` while it loads, `null` when the page has none. */
function usePagePicture(url: string) {
  const [found, setFound] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    if (!web(url)) return setFound(null);
    let current = true;
    setFound(undefined);
    loadPreview(url).then((p) => current && setFound(p?.image?.startsWith("data:image/") ? p.image : null));
    return () => {
      current = false;
    };
  }, [url]);
  return found;
}

function SurfaceImage({ props }: { props: Props }) {
  const url = String(props.url ?? "").trim();
  const own = url.startsWith("/api/");
  const picture = usePicture(own ? url : undefined);
  const page = usePagePicture(own ? "" : url);
  const src = own ? picture.url : page;
  const failed = own ? picture.failed : page === null;
  const variant = props.variant || "mediumFeature";
  const fit = FIT[props.fit || "cover"] ?? "cover";
  if (failed || !url) return null;
  return (
    <span className={`simg simg-${variant}${src ? "" : " loading"}`}>
      {src && <img src={src} alt={props.description || ""} style={{ objectFit: fit as React.CSSProperties["objectFit"] }} />}
    </span>
  );
}

export const surfaceImage = createComponentImplementation(ImageApi, SurfaceImage as never);

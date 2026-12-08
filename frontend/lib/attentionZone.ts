/* The attention zone outside a shop door, drawn in the marker. This is the same geometry as the backend
   (backend/places.py: auto_front_strip, used by to_pixels): the door line pushed away from the shop by `depth`
   door lengths. It is worked out in the frame's PIXELS, as the backend does, because a perpendicular in
   fractions of a frame that is not square would not be a perpendicular in the picture.

   Which side is outside comes from the door line and the inside pin, never from a fixed direction:
   line_side(a, b, p) = (dx * (p.y - a.y) - dy * (p.x - a.x)) / length is positive on one side, the pin's side is
   inside, and the way out is minus that side's direction. Keep this file and places.py in step. */
import type { Point } from '@/lib/api';

export const DEFAULT_FRONT_DEPTH = 0.5;   // backend places.FRONT_DEPTH default

/* The zone's four corners in frame pixels, or null while there is no usable door line and pin. */
export function attentionZonePx(door: Point[], inside: Point | null, depth: number, w: number, h: number): Point[] | null {
  if (door.length < 2 || !inside || !(depth > 0) || !(w > 0) || !(h > 0)) return null;
  const a: Point = [door[0][0] * w, door[0][1] * h];
  const b: Point = [door[1][0] * w, door[1][1] * h];
  const pin: Point = [inside[0] * w, inside[1] * h];
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const len = Math.hypot(dx, dy);
  if (len === 0) return null;
  const side = (dx * (pin[1] - a[1]) - dy * (pin[0] - a[0])) / len;
  if (side === 0) return null;                        // the pin sits on the door line
  const sign = side > 0 ? 1 : -1;
  const ox = (sign * dy / len) * depth * len;         // outward: minus the direction that increases line_side
  const oy = (-sign * dx / len) * depth * len;
  return [a, b, [b[0] + ox, b[1] + oy], [a[0] + ox, a[1] + oy]];
}

/* The same corners as fractions of the frame (they may lie slightly outside it near an edge). */
export function attentionZone(door: Point[], inside: Point | null, depth: number, w: number, h: number): Point[] | null {
  const px = attentionZonePx(door, inside, depth, w, h);
  return px && px.map(([x, y]) => [x / w, y / h] as Point);
}

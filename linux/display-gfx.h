/* Batched GLES2 drawing for the panel, plus FreeType text.
 *
 * Deliberately small. The panel draws lines, filled shapes and text, and nothing else, so this is
 * one shader, one vertex stream and a flush whenever the bound texture changes. Solids bind a 1x1
 * white texture, so a solid and a glyph are the same draw call shape and layering just works in
 * submission order -- the dial's needle has to land on top of its scale, and a "solids first, text
 * second" split would have put it underneath.
 *
 * Everything is in LOGICAL landscape coordinates: 0,0 top-left of a 1280x720 image, y down. The
 * rotation onto the panel's native 720x1280 portrait framebuffer lives in the projection matrix
 * (gfx_init's `rotate`), so no drawing code knows the panel is sideways.
 */
#ifndef ANTINODE_DISPLAY_GFX_H
#define ANTINODE_DISPLAY_GFX_H

#include <stdbool.h>

typedef struct { float r, g, b, a; } gfx_rgba;
typedef struct gfx_font gfx_font;

/* `rotate` is 0, 90, 180 or 270 degrees clockwise: how the landscape image is laid onto the
 * framebuffer. Which one is right depends on which way round the panel is bolted, so it is a
 * command-line option and `--probe` prints what the panel reports. */
bool gfx_init(int fb_w, int fb_h, int logical_w, int logical_h, int rotate);
void gfx_shutdown(void);

/* The logical-to-panel matrix, rotation included, for a pass that draws with its own shader. */
const float *gfx_mvp(void);

void gfx_begin(void);
void gfx_end(void);                      /* flush the batch */
void gfx_clear(gfx_rgba c);

void gfx_rect(float x, float y, float w, float h, gfx_rgba c);
void gfx_rrect(float x, float y, float w, float h, float r, gfx_rgba c);
void gfx_rrect_line(float x, float y, float w, float h, float r, float wid, gfx_rgba c);
void gfx_vgrad(float x, float y, float w, float h, gfx_rgba top, gfx_rgba bot);
void gfx_line(float x0, float y0, float x1, float y1, float wid, gfx_rgba c);
/* `xy` is n interleaved x,y pairs. Joins are not mitred: at the widths used here (1-5 px) the
 * gap at a join is under a pixel, and mitring a 480-point spectrum every frame is not free. */
void gfx_polyline(const float *xy, int n, float wid, gfx_rgba c);
void gfx_arc(float cx, float cy, float r, float a0, float a1, float wid, gfx_rgba c);
void gfx_circle(float cx, float cy, float r, gfx_rgba c);

/* One atlas per pixel size, ASCII 32..126. The appliance is ASCII-only anyway -- the desktop has
 * the same rule for the same reason, and test_gui.py guards that half. */
gfx_font *gfx_font_open(const char *ttf_path, int px);
float gfx_text_w(gfx_font *f, const char *s);
float gfx_text_h(gfx_font *f);
/* x,y is the LEFT BASELINE. gfx_text_mid and _right take the same y. */
void gfx_text(gfx_font *f, float x, float y, const char *s, gfx_rgba c);
void gfx_text_mid(gfx_font *f, float cx, float y, const char *s, gfx_rgba c);
void gfx_text_right(gfx_font *f, float rx, float y, const char *s, gfx_rgba c);

/* One textured quad, outside the batch: the spectrogram is a scrolling ring texture and nothing
 * else in the panel needs a texture that is not a glyph atlas, so it gets its own draw call rather
 * than per-vertex texture selection in the batch. `tex` is a GLuint. */
void gfx_blit_tex(unsigned tex, float x, float y, float w, float h,
                  float u0, float v0, float u1, float v1);

/* ---- a retained mesh, for geometry that outlives a frame ----------------------
 *
 * The batch above regenerates everything every frame, which is right for anything whose shape
 * changes every frame and wrong for the waterfall: 31 of its 32 traces are FINISHED PICTURES that
 * only need to slide backwards. A mesh keeps them in GPU memory and each frame costs one draw
 * call per trace plus a matrix, instead of 36000 vertices rebuilt and re-uploaded.
 *
 * Slots are fixed-size so a trace can be replaced in place as the ring turns. */
typedef struct gfx_mesh gfx_mesh;

gfx_mesh *gfx_mesh_create(int slots, int verts_per_slot);
void gfx_mesh_reset(gfx_mesh *m);                       /* start staging one slot */
void gfx_mesh_polyline(gfx_mesh *m, const float *xy, int n, float wid, gfx_rgba c);
void gfx_mesh_upload(gfx_mesh *m, int slot);            /* staged verts -> that slot */
/* Draw one slot, scaled about `xc` in x by `k` and shifted down by `yoff`, tinted by `tint`.
 * That is exactly the waterfall's recession: compress toward the centre of the log axis, lift by
 * age, fade by age -- and all three are uniforms, so the geometry never moves. */
void gfx_mesh_draw(gfx_mesh *m, int slot, float k, float xc, float yoff, gfx_rgba tint);

/* Counters, read by the housekeeping tick. Vertices say how heavy a mode is; flushes say how
 * badly it is batched, which is the one that creeps. */
void gfx_stats(unsigned long *verts, unsigned long *flushes);

/* Vertices PUSHED so far, not reset. `gfx_stats`'s count only ticks on a flush, so it cannot
 * attribute geometry to the panel that produced it -- which is how a change that halved the
 * waterfall's time appeared not to change its vertex count at all. Read this either side of a
 * panel to get its real geometry. */
unsigned long gfx_pushed(void);

#endif

/* See display-gfx.h. */
#include "display-gfx.h"

#include <GLES2/gl2.h>
#include <ft2build.h>
#include FT_FREETYPE_H

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_VERTS (1 << 17)              /* 131072: LAB's waterfall is the heaviest, ~40k */

typedef struct { float x, y, u, v; unsigned char r, g, b, a; } vtx;

static struct {
    vtx *buf;
    int n;
    GLuint prog, vbo, white, bound;
    GLint a_pos, a_uv, a_col, u_mvp, u_tex, u_rgb, u_tint;
    int rgb;          /* is the bound texture an image, or coverage? */
    GLenum prim;      /* GL_TRIANGLES, or GL_LINES for hairlines */
    float mvp[16];
    unsigned long verts, flushes, pushed;
    FT_Library ft;
} G;

static const char *VS =
    "attribute vec2 a_pos;\n"
    "attribute vec2 a_uv;\n"
    "attribute vec4 a_col;\n"
    "uniform mat4 u_mvp;\n"
    "uniform vec4 u_tint;\n"
    "varying vec2 v_uv;\n"
    "varying vec4 v_col;\n"
    "void main(){ v_uv=a_uv; v_col=a_col*u_tint; gl_Position=u_mvp*vec4(a_pos,0.0,1.0); }\n";

/* TWO kinds of texture, and the difference is not cosmetic.
 *
 * A glyph atlas and the 1x1 white solid carry COVERAGE in alpha and nothing in RGB, so they take
 * the vertex colour and modulate its alpha. An IMAGE -- the spectrogram's scrolling ring -- carries
 * the colour itself, and must be multiplied whole.
 *
 * The first cut had only the coverage line. The spectrogram therefore drew its own alpha (255
 * everywhere) against a white vertex colour: a solid white rectangle where the jet colormap should
 * be. Reported from the room as "the spectrogram is not working", and invisible in any test that
 * did not put a real image through it. `u_rgb` selects, and it changes at most twice a frame. */
static const char *FS =
    "precision mediump float;\n"
    "varying vec2 v_uv;\n"
    "varying vec4 v_col;\n"
    "uniform sampler2D u_tex;\n"
    "uniform float u_rgb;\n"
    "void main(){\n"
    "  vec4 t = texture2D(u_tex, v_uv);\n"
    "  gl_FragColor = mix(vec4(v_col.rgb, v_col.a * t.a), v_col * t, u_rgb);\n"
    "}\n";

static GLuint compile(GLenum kind, const char *src)
{
    GLuint s = glCreateShader(kind);
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[1024];
        glGetShaderInfoLog(s, sizeof log, NULL, log);
        fprintf(stderr, "display: shader: %s\n", log);
        return 0;
    }
    return s;
}

/* Logical landscape -> clip space, with the rotation folded in.
 *
 * The panel is 720x1280 NATIVE PORTRAIT (confirmed in the vendor's own specification), so a
 * landscape image is always a rotation. Doing it here costs nothing: it is two coefficients in a
 * matrix the GPU applies anyway. The alternative -- a KMS plane rotation property -- may not exist
 * on this panel, and depending on it before checking is how a display bring-up loses an evening. */
static void build_mvp(float *m, int fbw, int fbh, int lw, int lh, int rot)
{
    memset(m, 0, 16 * sizeof(float));
    m[10] = 1.0f; m[15] = 1.0f;
    float a = 0, b = 0, c = 0, d = 0, e = 0, f = 0;   /* xc = a*x + b*y + c, yc = d*x + e*y + f */
    switch (((rot % 360) + 360) % 360) {
    case 90:                                          /* image's top edge down the panel's right */
        b = -2.0f / (float)fbw; c = 1.0f;
        d = -2.0f / (float)fbh; f = 1.0f;
        break;
    case 270:
        b = 2.0f / (float)fbw; c = -1.0f;
        d = 2.0f / (float)fbh; f = -1.0f;
        break;
    case 180:
        a = -2.0f / (float)fbw; c = 1.0f;
        e = 2.0f / (float)fbh; f = -1.0f;
        break;
    default:
        a = 2.0f / (float)fbw; c = -1.0f;
        e = -2.0f / (float)fbh; f = 1.0f;
        break;
    }
    (void)lw; (void)lh;
    m[0] = a; m[4] = b; m[12] = c;                    /* column-major: m[col*4+row] */
    m[1] = d; m[5] = e; m[13] = f;
}

bool gfx_init(int fb_w, int fb_h, int logical_w, int logical_h, int rotate)
{
    G.buf = malloc(sizeof(vtx) * MAX_VERTS);
    if (!G.buf) return false;
    GLuint vs = compile(GL_VERTEX_SHADER, VS), fs = compile(GL_FRAGMENT_SHADER, FS);
    if (!vs || !fs) return false;
    G.prog = glCreateProgram();
    glAttachShader(G.prog, vs);
    glAttachShader(G.prog, fs);
    glBindAttribLocation(G.prog, 0, "a_pos");
    glBindAttribLocation(G.prog, 1, "a_uv");
    glBindAttribLocation(G.prog, 2, "a_col");
    glLinkProgram(G.prog);
    GLint ok = 0;
    glGetProgramiv(G.prog, GL_LINK_STATUS, &ok);
    if (!ok) { fprintf(stderr, "display: program link failed\n"); return false; }
    G.a_pos = 0; G.a_uv = 1; G.a_col = 2;
    G.u_mvp = glGetUniformLocation(G.prog, "u_mvp");
    G.u_tex = glGetUniformLocation(G.prog, "u_tex");
    G.u_rgb = glGetUniformLocation(G.prog, "u_rgb");
    G.u_tint = glGetUniformLocation(G.prog, "u_tint");
    glGenBuffers(1, &G.vbo);

    unsigned char px = 255;
    glGenTextures(1, &G.white);
    glBindTexture(GL_TEXTURE_2D, G.white);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_ALPHA, 1, 1, 0, GL_ALPHA, GL_UNSIGNED_BYTE, &px);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);

    build_mvp(G.mvp, fb_w, fb_h, logical_w, logical_h, rotate);
    glViewport(0, 0, fb_w, fb_h);
    glDisable(GL_DEPTH_TEST);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
    if (FT_Init_FreeType(&G.ft)) { fprintf(stderr, "display: FreeType init failed\n"); return false; }
    return true;
}

const float *gfx_mvp(void) { return G.mvp; }

void gfx_shutdown(void) { free(G.buf); G.buf = NULL; }

static void flush(void)
{
    if (G.n == 0) return;
    glUseProgram(G.prog);
    glUniformMatrix4fv(G.u_mvp, 1, GL_FALSE, G.mvp);
    glUniform1i(G.u_tex, 0);
    glUniform1f(G.u_rgb, G.rgb ? 1.0f : 0.0f);
    glUniform4f(G.u_tint, 1.0f, 1.0f, 1.0f, 1.0f);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, G.bound ? G.bound : G.white);
    glBindBuffer(GL_ARRAY_BUFFER, G.vbo);
    glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)(sizeof(vtx) * G.n), G.buf, GL_STREAM_DRAW);
    glEnableVertexAttribArray(0);
    glEnableVertexAttribArray(1);
    glEnableVertexAttribArray(2);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, sizeof(vtx), (void *)0);
    glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, sizeof(vtx), (void *)(sizeof(float) * 2));
    glVertexAttribPointer(2, 4, GL_UNSIGNED_BYTE, GL_TRUE, sizeof(vtx), (void *)(sizeof(float) * 4));
    glDrawArrays(G.prim ? G.prim : GL_TRIANGLES, 0, G.n);
    G.verts += (unsigned long)G.n;
    G.flushes++;
    G.n = 0;
}

/* A change of texture OR of kind ends the batch: both are uniform/binding state. */
static void use_tex_mode(GLuint t, int rgb)
{
    if (t != G.bound || rgb != G.rgb || G.prim != GL_TRIANGLES) {
        flush();
        G.bound = t; G.rgb = rgb; G.prim = GL_TRIANGLES;
    }
}

static void use_tex(GLuint t) { use_tex_mode(t, 0); }

/* A colour packed to the wire format. Four float multiplies and four casts, done ONCE for a
 * primitive instead of once for each of its vertices -- the waterfall alone submits ~37000
 * vertices a frame, and every one of them was repeating the same conversion of the same colour. */
typedef struct { unsigned char r, g, b, a; } rgba8;

static rgba8 pack(gfx_rgba c)
{
    rgba8 o;
    o.r = (unsigned char)(c.r * 255.0f);
    o.g = (unsigned char)(c.g * 255.0f);
    o.b = (unsigned char)(c.b * 255.0f);
    o.a = (unsigned char)(c.a * 255.0f);
    return o;
}

static void pushp(float x, float y, float u, float v, rgba8 c)
{
    G.pushed++;
    if (G.n >= MAX_VERTS - 3) flush();
    vtx *p = &G.buf[G.n++];
    p->x = x; p->y = y; p->u = u; p->v = v;
    p->r = c.r; p->g = c.g; p->b = c.b; p->a = c.a;
}

static void push(float x, float y, float u, float v, gfx_rgba c)
{
    pushp(x, y, u, v, pack(c));
}

static void quad(float x0, float y0, float x1, float y1, float x2, float y2,
                 float x3, float y3, gfx_rgba c)
{
    push(x0, y0, 0.5f, 0.5f, c); push(x1, y1, 0.5f, 0.5f, c); push(x2, y2, 0.5f, 0.5f, c);
    push(x0, y0, 0.5f, 0.5f, c); push(x2, y2, 0.5f, 0.5f, c); push(x3, y3, 0.5f, 0.5f, c);
}

void gfx_begin(void) { G.n = 0; G.bound = G.white; G.rgb = 0; G.prim = GL_TRIANGLES; }
void gfx_end(void) { flush(); }

void gfx_clear(gfx_rgba c)
{
    flush();
    glClearColor(c.r, c.g, c.b, c.a);
    glClear(GL_COLOR_BUFFER_BIT);
}

void gfx_rect(float x, float y, float w, float h, gfx_rgba c)
{
    use_tex(G.white);
    quad(x, y, x + w, y, x + w, y + h, x, y + h, c);
}

void gfx_vgrad(float x, float y, float w, float h, gfx_rgba t, gfx_rgba b)
{
    use_tex(G.white);
    push(x, y, .5f, .5f, t); push(x + w, y, .5f, .5f, t); push(x + w, y + h, .5f, .5f, b);
    push(x, y, .5f, .5f, t); push(x + w, y + h, .5f, .5f, b); push(x, y + h, .5f, .5f, b);
}

static void fan(float cx, float cy, float r, float a0, float a1, int seg, gfx_rgba c)
{
    for (int i = 0; i < seg; i++) {
        float p = a0 + (a1 - a0) * (float)i / (float)seg;
        float q = a0 + (a1 - a0) * (float)(i + 1) / (float)seg;
        push(cx, cy, .5f, .5f, c);
        push(cx + r * cosf(p), cy + r * sinf(p), .5f, .5f, c);
        push(cx + r * cosf(q), cy + r * sinf(q), .5f, .5f, c);
    }
}

void gfx_circle(float cx, float cy, float r, gfx_rgba c)
{
    use_tex(G.white);
    fan(cx, cy, r, 0.0f, 6.2831853f, r < 8 ? 12 : 28, c);
}

void gfx_rrect(float x, float y, float w, float h, float r, gfx_rgba c)
{
    use_tex(G.white);
    if (r < 0.5f) { gfx_rect(x, y, w, h, c); return; }
    if (r > w / 2) r = w / 2;
    if (r > h / 2) r = h / 2;
    gfx_rect(x + r, y, w - 2 * r, h, c);
    gfx_rect(x, y + r, r, h - 2 * r, c);
    gfx_rect(x + w - r, y + r, r, h - 2 * r, c);
    const float PI = 3.14159265f;
    fan(x + r, y + r, r, PI, 1.5f * PI, 8, c);
    fan(x + w - r, y + r, r, 1.5f * PI, 2.0f * PI, 8, c);
    fan(x + w - r, y + h - r, r, 0.0f, 0.5f * PI, 8, c);
    fan(x + r, y + h - r, r, 0.5f * PI, PI, 8, c);
}

void gfx_line(float x0, float y0, float x1, float y1, float wid, gfx_rgba c)
{
    use_tex(G.white);
    float dx = x1 - x0, dy = y1 - y0, len = sqrtf(dx * dx + dy * dy);
    if (len < 1e-6f) return;
    float nx = -dy / len * wid * 0.5f, ny = dx / len * wid * 0.5f;
    quad(x0 + nx, y0 + ny, x1 + nx, y1 + ny, x1 - nx, y1 - ny, x0 - nx, y0 - ny, c);
}

void gfx_polyline(const float *xy, int n, float wid, gfx_rgba c)
{
    use_tex(G.white);
    rgba8 p = pack(c);
    const float half = wid * 0.5f;
    for (int i = 0; i + 1 < n; i++) {
        float x0 = xy[2 * i], y0 = xy[2 * i + 1], x1 = xy[2 * i + 2], y1 = xy[2 * i + 3];
        float dx = x1 - x0, dy = y1 - y0;
        float len2 = dx * dx + dy * dy;
        if (len2 < 1e-12f) continue;
        float inv = half / sqrtf(len2);
        float nx = -dy * inv, ny = dx * inv;
        pushp(x0 + nx, y0 + ny, .5f, .5f, p);
        pushp(x1 + nx, y1 + ny, .5f, .5f, p);
        pushp(x1 - nx, y1 - ny, .5f, .5f, p);
        pushp(x0 + nx, y0 + ny, .5f, .5f, p);
        pushp(x1 - nx, y1 - ny, .5f, .5f, p);
        pushp(x0 - nx, y0 - ny, .5f, .5f, p);
    }
}

void gfx_arc(float cx, float cy, float r, float a0, float a1, float wid, gfx_rgba c)
{
    use_tex(G.white);
    int seg = (int)(fabsf(a1 - a0) * r / 6.0f);
    if (seg < 8) seg = 8;
    if (seg > 256) seg = 256;
    float in = r - wid * 0.5f, out = r + wid * 0.5f;
    for (int i = 0; i < seg; i++) {
        float p = a0 + (a1 - a0) * (float)i / (float)seg;
        float q = a0 + (a1 - a0) * (float)(i + 1) / (float)seg;
        quad(cx + in * cosf(p), cy + in * sinf(p), cx + out * cosf(p), cy + out * sinf(p),
             cx + out * cosf(q), cy + out * sinf(q), cx + in * cosf(q), cy + in * sinf(q), c);
    }
}

void gfx_rrect_line(float x, float y, float w, float h, float r, float wid, gfx_rgba c)
{
    const float PI = 3.14159265f;
    gfx_line(x + r, y, x + w - r, y, wid, c);
    gfx_line(x + r, y + h, x + w - r, y + h, wid, c);
    gfx_line(x, y + r, x, y + h - r, wid, c);
    gfx_line(x + w, y + r, x + w, y + h - r, wid, c);
    if (r >= 0.5f) {
        gfx_arc(x + r, y + r, r, PI, 1.5f * PI, wid, c);
        gfx_arc(x + w - r, y + r, r, 1.5f * PI, 2.0f * PI, wid, c);
        gfx_arc(x + w - r, y + h - r, r, 0.0f, 0.5f * PI, wid, c);
        gfx_arc(x + r, y + h - r, r, 0.5f * PI, PI, wid, c);
    }
}

/* ---------------------------------------------------------------------- text */

#define GLYPH_LO 32
#define GLYPH_HI 126
#define NGLYPH (GLYPH_HI - GLYPH_LO + 1)

/* ONE atlas for every size and weight, not one per face.
 *
 * The batch flushes whenever the bound texture changes, so a face per size meant a draw call
 * every time the panel changed type size -- measured at 24 flushes a frame, with `chrome` costing
 * 135 us to draw 1254 vertices, which is flush overhead and not geometry. Thirteen faces at the
 * sizes this panel uses need about 2M pixels; a 2048x2048 alpha atlas is 4 MB and holds them with
 * room to spare.
 *
 * Packed by a plain row cursor. The faces are opened once at startup and never freed, so there is
 * nothing to reclaim and a shelf packer would be machinery for a problem this does not have. */
#define ATLAS_DIM 2048

static struct {
    GLuint tex;
    unsigned char *px;
    int x, y, rowh;
} ATLAS;

struct gfx_font {
    int px;
    float asc, desc;
    struct { float u0, v0, u1, v1; float bx, by, w, h, adv; } g[NGLYPH];
};

static bool atlas_ready(void)
{
    if (ATLAS.tex) return true;
    ATLAS.px = calloc((size_t)ATLAS_DIM * ATLAS_DIM, 1);
    if (!ATLAS.px) return false;
    glGenTextures(1, &ATLAS.tex);
    glBindTexture(GL_TEXTURE_2D, ATLAS.tex);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_ALPHA, ATLAS_DIM, ATLAS_DIM, 0, GL_ALPHA,
                 GL_UNSIGNED_BYTE, ATLAS.px);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    ATLAS.x = ATLAS.y = 1;
    ATLAS.rowh = 0;
    return true;
}

gfx_font *gfx_font_open(const char *ttf_path, int px)
{
    FT_Face face;
    if (!atlas_ready()) return NULL;
    if (FT_New_Face(G.ft, ttf_path, 0, &face)) {
        fprintf(stderr, "display: cannot open font %s\n", ttf_path);
        return NULL;
    }
    FT_Set_Pixel_Sizes(face, 0, (FT_UInt)px);
    gfx_font *f = calloc(1, sizeof *f);
    f->px = px;
    f->asc = (float)face->size->metrics.ascender / 64.0f;
    f->desc = (float)face->size->metrics.descender / 64.0f;
    for (int i = 0; i < NGLYPH; i++) {
        if (FT_Load_Char(face, (FT_ULong)(GLYPH_LO + i), FT_LOAD_RENDER)) continue;
        FT_GlyphSlot sl = face->glyph;
        int w = (int)sl->bitmap.width, h = (int)sl->bitmap.rows;
        if (ATLAS.x + w + 2 >= ATLAS_DIM) {
            ATLAS.x = 1;
            ATLAS.y += ATLAS.rowh;
            ATLAS.rowh = 0;
        }
        if (ATLAS.y + h + 2 >= ATLAS_DIM) {
            fprintf(stderr, "display: font atlas full at %d px -- drop a size\n", px);
            break;
        }
        if (h + 2 > ATLAS.rowh) ATLAS.rowh = h + 2;
        for (int r = 0; r < h; r++)
            memcpy(ATLAS.px + (size_t)(ATLAS.y + r) * ATLAS_DIM + ATLAS.x,
                   sl->bitmap.buffer + (size_t)r * w, (size_t)w);
        f->g[i].u0 = (float)ATLAS.x / ATLAS_DIM;
        f->g[i].v0 = (float)ATLAS.y / ATLAS_DIM;
        f->g[i].u1 = (float)(ATLAS.x + w) / ATLAS_DIM;
        f->g[i].v1 = (float)(ATLAS.y + h) / ATLAS_DIM;
        f->g[i].w = (float)w;
        f->g[i].h = (float)h;
        f->g[i].bx = (float)sl->bitmap_left;
        f->g[i].by = (float)sl->bitmap_top;
        f->g[i].adv = (float)sl->advance.x / 64.0f;
        ATLAS.x += w + 2;
    }
    /* Uploaded whole rather than per glyph: this runs a dozen times at startup and never again,
     * and one 4 MB upload is cheaper than 95 sub-uploads a face. */
    glBindTexture(GL_TEXTURE_2D, ATLAS.tex);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, ATLAS_DIM, ATLAS_DIM, GL_ALPHA,
                    GL_UNSIGNED_BYTE, ATLAS.px);
    glBindTexture(GL_TEXTURE_2D, G.bound ? G.bound : G.white);
    FT_Done_Face(face);
    return f;
}

float gfx_text_w(gfx_font *f, const char *s)
{
    if (!f || !s) return 0;
    float w = 0;
    for (; *s; s++) {
        unsigned char ch = (unsigned char)*s;
        if (ch < GLYPH_LO || ch > GLYPH_HI) ch = '?';
        w += f->g[ch - GLYPH_LO].adv;
    }
    return w;
}

float gfx_text_h(gfx_font *f) { return f ? f->asc - f->desc : 0; }

void gfx_text(gfx_font *f, float x, float y, const char *s, gfx_rgba c)
{
    if (!f || !s) return;
    use_tex(ATLAS.tex);
    rgba8 pc = pack(c);
    for (; *s; s++) {
        unsigned char ch = (unsigned char)*s;
        /* Anything outside ASCII draws as '?', which is exactly what the desktop's built-in font
         * does with it. Better a visible question mark than a silent hole. */
        if (ch < GLYPH_LO || ch > GLYPH_HI) ch = '?';
        int i = ch - GLYPH_LO;
        float gx = x + f->g[i].bx, gy = y - f->g[i].by;
        float gw = f->g[i].w, gh = f->g[i].h;
        if (gw > 0 && gh > 0) {
            if (G.n >= MAX_VERTS - 6) flush();
            pushp(gx, gy, f->g[i].u0, f->g[i].v0, pc);
            pushp(gx + gw, gy, f->g[i].u1, f->g[i].v0, pc);
            pushp(gx + gw, gy + gh, f->g[i].u1, f->g[i].v1, pc);
            pushp(gx, gy, f->g[i].u0, f->g[i].v0, pc);
            pushp(gx + gw, gy + gh, f->g[i].u1, f->g[i].v1, pc);
            pushp(gx, gy + gh, f->g[i].u0, f->g[i].v1, pc);
        }
        x += f->g[i].adv;
    }
}

void gfx_text_mid(gfx_font *f, float cx, float y, const char *s, gfx_rgba c)
{
    gfx_text(f, cx - gfx_text_w(f, s) * 0.5f, y, s, c);
}

void gfx_text_right(gfx_font *f, float rx, float y, const char *s, gfx_rgba c)
{
    gfx_text(f, rx - gfx_text_w(f, s), y, s, c);
}

void gfx_blit_tex(unsigned tex, float x, float y, float w, float h,
                  float u0, float v0, float u1, float v1)
{
    use_tex_mode((GLuint)tex, 1);           /* an IMAGE: take its RGB, not just its coverage */
    gfx_rgba w1 = { 1, 1, 1, 1 };
    push(x, y, u0, v0, w1);
    push(x + w, y, u1, v0, w1);
    push(x + w, y + h, u1, v1, w1);
    push(x, y, u0, v0, w1);
    push(x + w, y + h, u1, v1, w1);
    push(x, y + h, u0, v1, w1);
    use_tex(G.white);
}

/* ---------------------------------------------------------------- retained mesh */

struct gfx_mesh {
    GLuint vbo;
    vtx *stage;
    int staged, stride, slots;
};

gfx_mesh *gfx_mesh_create(int slots, int verts_per_slot)
{
    gfx_mesh *m = calloc(1, sizeof *m);
    if (!m) return NULL;
    m->slots = slots;
    m->stride = verts_per_slot;
    m->stage = malloc(sizeof(vtx) * (size_t)verts_per_slot);
    if (!m->stage) { free(m); return NULL; }
    glGenBuffers(1, &m->vbo);
    glBindBuffer(GL_ARRAY_BUFFER, m->vbo);
    glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)(sizeof(vtx) * (size_t)slots * verts_per_slot),
                 NULL, GL_DYNAMIC_DRAW);
    glBindBuffer(GL_ARRAY_BUFFER, 0);
    return m;
}

void gfx_mesh_reset(gfx_mesh *m) { m->staged = 0; }

void gfx_mesh_polyline(gfx_mesh *m, const float *xy, int n, float wid, gfx_rgba c)
{
    rgba8 p = pack(c);
    const float half = wid * 0.5f;
    for (int i = 0; i + 1 < n; i++) {
        if (m->staged + 6 > m->stride) return;          /* a full slot is a sizing bug, not data */
        float x0 = xy[2 * i], y0 = xy[2 * i + 1], x1 = xy[2 * i + 2], y1 = xy[2 * i + 3];
        float dx = x1 - x0, dy = y1 - y0;
        float len2 = dx * dx + dy * dy;
        if (len2 < 1e-12f) continue;
        float inv = half / sqrtf(len2);
        float nx = -dy * inv, ny = dx * inv;
        const float vx[6] = { x0 + nx, x1 + nx, x1 - nx, x0 + nx, x1 - nx, x0 - nx };
        const float vy[6] = { y0 + ny, y1 + ny, y1 - ny, y0 + ny, y1 - ny, y0 - ny };
        for (int k = 0; k < 6; k++) {
            vtx *v = &m->stage[m->staged++];
            v->x = vx[k]; v->y = vy[k]; v->u = .5f; v->v = .5f;
            v->r = p.r; v->g = p.g; v->b = p.b; v->a = p.a;
        }
    }
}

void gfx_mesh_upload(gfx_mesh *m, int slot)
{
    if (slot < 0 || slot >= m->slots) return;
    /* Pad the slot so a short trace does not leave the previous one's tail behind it. */
    while (m->staged < m->stride) {
        vtx *v = &m->stage[m->staged++];
        memset(v, 0, sizeof *v);
    }
    glBindBuffer(GL_ARRAY_BUFFER, m->vbo);
    glBufferSubData(GL_ARRAY_BUFFER, (GLintptr)(sizeof(vtx) * (size_t)slot * m->stride),
                    (GLsizeiptr)(sizeof(vtx) * (size_t)m->stride), m->stage);
    glBindBuffer(GL_ARRAY_BUFFER, 0);
}

void gfx_mesh_draw(gfx_mesh *m, int slot, float k, float xc, float yoff, gfx_rgba tint)
{
    if (slot < 0 || slot >= m->slots) return;
    flush();                                            /* keep submission order intact */
    /* The per-slot transform folded into the projection rather than applied to the vertices:
     *   x' = k*x + xc*(1-k),  y' = y + yoff
     * composed with the base map xc_clip = a*x + b*y + c, yc_clip = d*x + e*y + f. */
    float tx = xc * (1.0f - k), ty = yoff;
    float mv[16];
    memcpy(mv, G.mvp, sizeof mv);
    float a = G.mvp[0], b = G.mvp[4], c = G.mvp[12];
    float d = G.mvp[1], e = G.mvp[5], f = G.mvp[13];
    mv[0] = a * k;  mv[4] = b;  mv[12] = a * tx + b * ty + c;
    mv[1] = d * k;  mv[5] = e;  mv[13] = d * tx + e * ty + f;

    glUseProgram(G.prog);
    glUniformMatrix4fv(G.u_mvp, 1, GL_FALSE, mv);
    glUniform1i(G.u_tex, 0);
    glUniform1f(G.u_rgb, 0.0f);
    glUniform4f(G.u_tint, tint.r, tint.g, tint.b, tint.a);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, G.white);
    glBindBuffer(GL_ARRAY_BUFFER, m->vbo);
    glEnableVertexAttribArray(0);
    glEnableVertexAttribArray(1);
    glEnableVertexAttribArray(2);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, sizeof(vtx), (void *)0);
    glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, sizeof(vtx), (void *)(sizeof(float) * 2));
    glVertexAttribPointer(2, 4, GL_UNSIGNED_BYTE, GL_TRUE, sizeof(vtx),
                          (void *)(sizeof(float) * 4));
    glDrawArrays(GL_TRIANGLES, slot * m->stride, m->stride);
    G.flushes++;
    G.bound = G.white;                                  /* the batch rebinds its own VBO on flush */
}

unsigned long gfx_pushed(void) { return G.pushed; }

void gfx_stats(unsigned long *verts, unsigned long *flushes)
{
    if (verts) *verts = G.verts;
    if (flushes) *flushes = G.flushes;
    G.verts = 0;
    G.flushes = 0;
}

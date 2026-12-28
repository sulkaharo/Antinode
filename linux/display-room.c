/* See display-room.h. Measured off screen on the reference Pi 5 before it was written, with
 * demo/surround/pi-bench/roombench.c: 45000 floor points and three glow levels take 6.3 ms of GPU
 * time a frame (p99 8.0) against 16.7 at 60 fps. */
#include "display-room.h"

#include <GLES3/gl3.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define POINTS 45000
#define MAXV 24576
#define NMIP 3
#define TANH 0.38386f                    /* tan of half the 42 degree field of view */
#define STR_(x) #x
#define STR(x) STR_(x)

typedef struct { float p[4], c[3], u[3]; } vert;
typedef struct { GLuint tex, fbo; int w, h; } target;

static struct {
    bool ok;
    int fbw, fbh;
    GLuint p_floor, p_quad, p_down, p_up, p_comp;
    GLint f_vp, f_t, f_n, f_spk, f_col, d_e, u_e, c_mvp;
    GLuint va_floor, vb_floor, va_quad, vb_quad, va_none, envt;
    target hdr, mip[NMIP];
    vert *v;
    int nv;
    float m[16];
    float env[ROOM_SPK][4];
    room_clock clk;
    unsigned long cols, gaps;
} R;

/* ------------------------------------------------------------------ shaders */

static const char *V_FLOOR =
    "#version 300 es\nprecision highp float; precision highp sampler2D;\n"
    "layout(location=0) in vec3 p; uniform mat4 vp; uniform float t; uniform int n;\n"
    "uniform vec2 spk[" STR(ROOM_SPK) "]; uniform vec3 col[" STR(ROOM_SPK) "]; uniform sampler2D env; out vec3 c;\n"
    "const float W=6.2831853*" STR(ROOM_COL_HZ) ".0/" STR(ROOM_COLS) ".0;\n"
    "void main(){ float h=0.0; vec3 s=vec3(0.0); float r=length(p.xy);\n"
    " for(int i=0;i<n;i++){ float d=distance(p.xy,spk[i]); float tau=t-d/4.2; float at=1.0/(1.0+0.42*d);\n"
    /* -0.5: blend the newest column with the one before it, never with the oldest beside it */
    "  vec3 e=textureLod(env,vec2((tau*" STR(ROOM_COL_HZ) ".0-0.5)/" STR(ROOM_COLS) ".0,(float(i)+0.5)/" STR(ROOM_SPK) ".0),0.0).rgb;\n"
    "  float wl=sin(-tau*W*" STR(ROOM_W_LO_CYCLES) ".0), wm=sin(-tau*W*" STR(ROOM_W_MID_CYCLES) ".0);\n"
    "  h+=at*(e.r*wl*0.62+e.g*wm*0.26);\n"
    "  float cr=0.30+0.70*smoothstep(-0.2,1.0,wl*e.r+wm*e.g);\n"
    "  float k=mod(floor(tau*24.0),205.0);\n"
    "  float sp=e.b*e.b*step(0.93,fract(sin((p.z*977.0+k*7.13)*12.9898)*43758.5453))*3.5;\n"
    "  s+=col[i]*at*((e.r*0.7+e.g*1.1)*cr+sp); }\n"
    " s/=1.0+0.55*max(s.r,max(s.g,s.b));\n"                     /* many speakers at once: keep the hue */
    " float edge=1.0-smoothstep(6.4,10.0,r); float lum=0.5+p.z*0.8; gl_Position=vp*vec4(p.x,h,p.y,1.0);\n"
    " float px=937.8/max(gl_Position.w,0.05); gl_PointSize=2.0*max(0.019*px,0.75);\n"
    " c=(vec3(0.020,0.034,0.042)*lum+s*lum*(1.0+2.2*max(h,0.0)))*edge*min(1.0,0.019*px/0.75)*2.1; }\n";
static const char *F_FLOOR =
    "#version 300 es\nprecision mediump float; in vec3 c; out vec4 o;\n"
    "void main(){ vec2 q=gl_PointCoord*2.0-1.0; o=vec4(c*exp(-dot(q,q)*2.6),0.0); }\n";
static const char *V_QUAD =
    "#version 300 es\nprecision highp float; layout(location=0) in vec4 p; layout(location=1) in vec3 c;\n"
    "layout(location=2) in vec3 u; out vec3 vc; out vec3 vu; void main(){ gl_Position=p; vc=c; vu=u; }\n";
/* u.z 0: a hard shape with one-pixel soft edges. 1: a round glow. */
static const char *F_QUAD =
    "#version 300 es\nprecision highp float; in vec3 vc; in vec3 vu; out vec4 o;\n"
    "void main(){ float a; if(vu.z<0.5){ vec2 k=clamp((1.0-abs(vu.xy))/max(fwidth(vu.xy),vec2(1e-4)),0.0,1.0); a=k.x*k.y; }\n"
    " else a=max(exp(-dot(vu.xy,vu.xy)*5.0)-0.0067,0.0); o=vec4(vc*a,0.0); }\n";
static const char *V_FULL =
    "#version 300 es\nprecision highp float; out vec2 uv;\n"
    "void main(){ uv=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2)); gl_Position=vec4(uv*2.0-1.0,0.0,1.0); }\n";
static const char *F_DOWN =
    "#version 300 es\nprecision mediump float; in highp vec2 uv; uniform sampler2D a; uniform highp vec2 e; out vec4 o;\n"
    "void main(){ vec4 s=texture(a,uv)*4.0+texture(a,uv+e)+texture(a,uv-e)+texture(a,uv+vec2(e.x,-e.y))+texture(a,uv+vec2(-e.x,e.y));\n"
    " o=min(s/8.0,vec4(40.0)); }\n";
static const char *F_UP =
    "#version 300 es\nprecision mediump float; in highp vec2 uv; uniform sampler2D a; uniform highp vec2 e; out vec4 o;\n"
    "void main(){ highp vec2 h=e*0.5; o=(texture(a,uv+h)+texture(a,uv-h)+texture(a,uv+vec2(h.x,-h.y))+texture(a,uv+vec2(-h.x,h.y)))*0.25; }\n";
static const char *V_COMP =
    "#version 300 es\nprecision highp float; uniform mat4 mvp; out vec2 uv;\n"
    "void main(){ vec2 q=vec2(float(gl_VertexID&1),float(gl_VertexID>>1)); uv=vec2(q.x,1.0-q.y);\n"
    " gl_Position=mvp*vec4(q*vec2(" STR(1280) ".0," STR(720) ".0),0.0,1.0); }\n";
/* Vignette, a fade under the meters so they can be read, the panel's ink underneath, a tone curve that keeps the hue, sRGB, and dither. */
static const char *F_COMP =
    "#version 300 es\nprecision highp float; in vec2 uv; uniform sampler2D a; uniform sampler2D b; out vec4 o;\n"
    "void main(){ vec2 v=uv-0.5; vec3 c=texture(a,uv).rgb+texture(b,uv).rgb*0.24;\n"
    " c*=1.0-0.88*smoothstep(0.66,0.80,uv.x);\n"
    " c=c*(1.0-0.85*dot(v,v))+vec3(0.0043,0.0052,0.0061); float m=max(c.r,max(c.g,c.b)); float t=1.0-exp(-m);\n"
    " c=mix(c*t/max(m,1e-5),vec3(t),smoothstep(1.5,9.0,m)*0.7); c=1.055*pow(c,vec3(1.0/2.4))-0.055;\n"
    " float n=fract(sin(dot(gl_FragCoord.xy,vec2(12.9898,78.233)))*43758.5453); o=vec4(c+(n-0.5)/255.0,1.0); }\n";

static GLuint program(const char *name, const char *vs, const char *fs)
{
    GLuint p = glCreateProgram();
    const char *src[2] = { vs, fs };
    char log[1024] = "";
    GLint ok = 0;
    for (int i = 0; i < 2; i++) {
        GLuint o = glCreateShader(i ? GL_FRAGMENT_SHADER : GL_VERTEX_SHADER);
        glShaderSource(o, 1, &src[i], NULL);
        glCompileShader(o);
        glGetShaderiv(o, GL_COMPILE_STATUS, &ok);
        if (!ok) {
            glGetShaderInfoLog(o, sizeof log, NULL, log);
            fprintf(stderr, "display: room: %s shader: %s\n", name, log);
            return 0;
        }
        glAttachShader(p, o);
        glDeleteShader(o);
    }
    glLinkProgram(p);
    glGetProgramiv(p, GL_LINK_STATUS, &ok);
    if (!ok) {
        glGetProgramInfoLog(p, sizeof log, NULL, log);
        fprintf(stderr, "display: room: %s link: %s\n", name, log);
        return 0;
    }
    return p;
}

static bool make_target(target *r, int w, int h)
{
    r->w = w; r->h = h;
    glGenTextures(1, &r->tex);
    glBindTexture(GL_TEXTURE_2D, r->tex);
    glTexStorage2D(GL_TEXTURE_2D, 1, GL_R11F_G11F_B10F, w, h);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glGenFramebuffers(1, &r->fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, r->fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, r->tex, 0);
    return glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
}

/* display-gfx.c sets its blend mode once, at start-up, and binds its own buffers at every flush.
 * Everything else this pass touches is put back here, on every way out. */
static void gl_restore(void)
{
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glViewport(0, 0, R.fbw, R.fbh);
    glBindVertexArray(0);
    glActiveTexture(GL_TEXTURE1);
    glBindTexture(GL_TEXTURE_2D, 0);
    glActiveTexture(GL_TEXTURE0);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
}

/* ------------------------------------------------------------------- camera */

static void camera(double t)
{
    /* A slow sway, for depth. The meters sit on the right, so the room is shifted left. */
    float az = sinf((float)fmod(t * 0.21, 6.283185307)) * 0.13f;
    float el = 0.56f + sinf((float)fmod(t * 0.16, 6.283185307)) * 0.04f;
    const float d = 14.6f, at[3] = { 0.0f, 0.35f, 0.35f };
    float f[3] = { -sinf(az) * cosf(el), -sinf(el), -cosf(az) * cosf(el) };
    float eye[3] = { at[0] - f[0] * d, at[1] - f[1] * d, at[2] - f[2] * d };
    float r[3] = { cosf(az), 0.0f, -sinf(az) };
    float u[3] = { r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0] };
    const float sy = 1.0f / TANH, sx = sy * (float)AND_PANEL_H / (float)AND_PANEL_W;
    float re = 0, ue = 0, fe = 0;
    for (int i = 0; i < 3; i++) {
        R.m[i * 4] = r[i] * sx - 0.17f * f[i];
        R.m[i * 4 + 1] = u[i] * sy;
        R.m[i * 4 + 2] = 0.0f;
        R.m[i * 4 + 3] = f[i];
        re -= r[i] * eye[i]; ue -= u[i] * eye[i]; fe -= f[i] * eye[i];
    }
    R.m[12] = re * sx - 0.17f * fe;
    R.m[13] = ue * sy;
    R.m[14] = 0.0f;
    R.m[15] = fe;
}

static void clip(const float *w, float *o)
{
    for (int i = 0; i < 4; i++) o[i] = R.m[i] * w[0] + R.m[4 + i] * w[1] + R.m[8 + i] * w[2] + R.m[12 + i];
}

void room_project(float x, float y, float z, float *sx, float *sy)
{
    float w[3] = { x, y, z }, c[4];
    clip(w, c);
    *sx = (c[0] / c[3] * 0.5f + 0.5f) * (float)AND_PANEL_W;
    *sy = (0.5f - c[1] / c[3] * 0.5f) * (float)AND_PANEL_H;
}

/* --------------------------------------------------------------- primitives */

/* The palette's sRGB to linear light, near enough, times a brightness. */
static gfx_rgba hot(gfx_rgba c, float k) { return (gfx_rgba){ c.r * c.r * k, c.g * c.g * k, c.b * c.b * k, 1.0f }; }

static const float QU[6][2] = { { -1, -1 }, { -1, 1 }, { 1, -1 }, { 1, -1 }, { -1, 1 }, { 1, 1 } };

static void emit(const float c[4][4], gfx_rgba k, bool glow, bool ends)
{
    static const int ix[6] = { 0, 1, 2, 2, 1, 3 };
    if (R.nv + 6 > MAXV) return;
    for (int i = 0; i < 6; i++) {
        vert *v = &R.v[R.nv++];
        memcpy(v->p, c[ix[i]], sizeof v->p);
        v->c[0] = k.r; v->c[1] = k.g; v->c[2] = k.b;
        v->u[0] = QU[i][0]; v->u[1] = ends ? QU[i][1] : 0.0f; v->u[2] = glow ? 1.0f : 0.0f;
    }
}

/* Corners in the order left-bottom, left-top, right-bottom, right-top. */
static void quad(const float w[4][3], gfx_rgba k)
{
    float c[4][4];
    for (int i = 0; i < 4; i++) clip(w[i], c[i]);
    emit(c, k, false, true);
}

static void glow(float x, float y, float z, float r, gfx_rgba k)
{
    float w[3] = { x, y, z }, o[4], c[4][4];
    clip(w, o);
    for (int i = 0; i < 4; i++) {
        c[i][0] = o[0] + (i < 2 ? -r : r) / TANH * (float)AND_PANEL_H / (float)AND_PANEL_W;
        c[i][1] = o[1] + (i & 1 ? r : -r) / TANH;
        c[i][2] = 0.0f; c[i][3] = o[3];
    }
    emit(c, k, true, true);
}

/* A line `wid` pixels wide. The ends are not softened, so a polyline has no gaps at its joins. */
static void seg(const float *a, const float *b, float wid, gfx_rgba k)
{
    float p[4], q[4], c[4][4];
    clip(a, p); clip(b, q);
    float dx = (q[0] / q[3] - p[0] / p[3]) * (float)AND_PANEL_W, dy = (q[1] / q[3] - p[1] / p[3]) * (float)AND_PANEL_H;
    float len = sqrtf(dx * dx + dy * dy);
    if (len < 1e-3f) return;
    float nx = -dy / len * wid / (float)AND_PANEL_W, ny = dx / len * wid / (float)AND_PANEL_H;
    for (int i = 0; i < 4; i++) {
        const float *e = (i & 1) ? q : p;
        float s = i < 2 ? -1.0f : 1.0f;
        c[i][0] = e[0] + s * nx * e[3]; c[i][1] = e[1] + s * ny * e[3]; c[i][2] = 0.0f; c[i][3] = e[3];
    }
    emit(c, k, false, false);
}

static void arc(float x, float y, float z, float r, float a0, float a1, int n, float wid, gfx_rgba k)
{
    float p[3] = { x + r * sinf(a0), y, z - r * cosf(a0) };
    for (int i = 1; i <= n; i++) {
        float a = a0 + (a1 - a0) * (float)i / (float)n;
        float q[3] = { x + r * sinf(a), y, z - r * cosf(a) };
        seg(p, q, wid, k);
        memcpy(p, q, sizeof p);
    }
}

static void dashed(float x, float z, float r, int dashes, int n, gfx_rgba k)
{
    float st = 6.2831853f / (float)dashes;
    for (int i = 0; i < dashes; i++) arc(x, 0.04f, z, r, (float)i * st, ((float)i + 0.58f) * st, n, 2.0f, k);
}

/* -------------------------------------------------------------------- scene */

static void tower(const room_spk *s)
{
    int n = s->sub ? ROOM_SUB_BANDS : ROOM_BANDS;
    float h = s->sub ? 0.13f : 0.112f, hw = s->sub ? 0.62f : 0.30f;
    float l = sqrtf(s->x * s->x + s->z * s->z), tx = 1.0f, tz = 0.0f;
    if (!s->sub && l > 0.01f) { tx = -s->z / l; tz = s->x / l; }   /* it faces the listener */
    for (int b = 0; b < n; b++) {
        float v = s->band[b];
        for (int m = 0; m < 2; m++) {                              /* the second is its reflection */
            float sg = m ? -1.0f : 1.0f, k = m ? 0.13f * (1.0f - (float)b / (float)n) : 1.0f;
            float y0 = sg * (0.12f + (float)b * h), y1 = sg * (0.12f + ((float)b + 0.74f) * h);
            const float w[4][3] = { { s->x - tx * hw, y0, s->z - tz * hw }, { s->x - tx * hw, y1, s->z - tz * hw },
                                    { s->x + tx * hw, y0, s->z + tz * hw }, { s->x + tx * hw, y1, s->z + tz * hw } };
            quad(w, hot(s->band_col[b], (0.05f + 2.3f * v * v) * k));
        }
    }
    glow(s->x, s->sub ? 0.4f : 1.1f, s->z, 1.5f + 1.1f * s->level, hot(s->col, 0.85f * s->level * s->level));
}

static void build_scene(const room_scene *s)
{
    R.nv = 0;
    for (int i = 0; i < s->n; i++) {
        if (s->spk[i].on) tower(&s->spk[i]);
        else dashed(s->spk[i].x, s->spk[i].z, 0.42f, 12, 2, hot(s->line, 3.0f));
    }
    if (s->phantom_c) dashed(0.0f, -ROOM_R, 0.42f, 12, 2, hot(s->line, 3.0f));
    dashed(0.0f, 0.0f, ROOM_R * 0.5f, 24, 3, hot(s->line, 2.7f));
    dashed(0.0f, 0.0f, ROOM_R, 24, 3, hot(s->line, 2.7f));
    for (int i = 0; i < s->n_ring; i++) {
        float k = 1.0f - s->ring[i].u;
        arc(s->ring[i].x, 0.05f, s->ring[i].z, 0.5f + 1.3f * s->ring[i].u, 0.0f, 6.2831853f, 32, 2.0f,
            hot(s->ring[i].col, 0.9f * s->ring[i].a * k * k));
    }
    for (int i = 0; i < s->n_poly; i++) {
        const float *a = s->poly[i], *b = s->poly[(i + 1) % s->n_poly];
        const float o[3] = { 0.0f, 0.1f, 0.0f }, p[3] = { a[0], 0.1f, a[1] }, q[3] = { b[0], 0.1f, b[1] };
        float c[4][4];
        clip(o, c[0]); clip(p, c[1]); clip(q, c[2]); memcpy(c[3], c[2], sizeof c[3]);
        int v0 = R.nv;
        emit(c, hot(s->accent, 0.05f), false, true);
        for (int v = v0; v < R.nv; v++) R.v[v].u[0] = R.v[v].u[1] = 0.0f;   /* a fill has no edges */
        seg(p, q, 3.0f, hot(s->accent, 1.05f));
    }
    if (s->have_dot) {
        for (int i = 1; i < s->n_trail; i++) {
            float a = (float)i / (float)s->n_trail;
            const float p[3] = { s->trail[i - 1][0], 0.12f, s->trail[i - 1][1] };
            const float q[3] = { s->trail[i][0], 0.12f, s->trail[i][1] };
            seg(p, q, 1.0f + 4.0f * a * a, hot(s->text, 0.8f * a * a));
        }
        glow(s->dot[0], 0.12f, s->dot[1], 0.5f + (1.0f - s->focus) * 1.2f, hot(s->text, 0.35f));
        glow(s->dot[0], 0.12f, s->dot[1], 0.26f, hot(s->text, 2.2f));
    }
    glow(0.0f, 0.05f, 0.0f, 0.30f, hot(s->text, 0.5f));
}

/* The ripples' source: each speaker's bass, mid and treble, one column every sixtieth of a second.
 * The levels arrive 15 times a second, so each column steps towards the latest with a fast rise
 * and a slower fall; the wave leaves the speaker smooth instead of in 66 ms stairs. */
static void env_push(const room_scene *s, double t)
{
    bool gap = false;
    int n = room_columns(&R.clk, t, &gap);
    if (gap) R.gaps++;
    R.cols += (unsigned long)n;
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, R.envt);
    for (int k = n - 1; k >= 0; k--) {
        for (int i = 0; i < ROOM_SPK; i++)
            for (int j = 0; j < 3; j++) {
                float want = i < s->n && s->spk[i].on ? s->spk[i].env[j] : 0.0f;
                R.env[i][j] += (want - R.env[i][j]) * (want > R.env[i][j] ? 0.34f : 0.10f);
            }
        glTexSubImage2D(GL_TEXTURE_2D, 0, room_slot(&R.clk, k), 0, 1, ROOM_SPK,
                        GL_RGBA, GL_FLOAT, R.env);
    }
}

static void blur_pass(GLuint p, GLint e, const target *to, const target *from, bool add)
{
    glBindFramebuffer(GL_FRAMEBUFFER, to->fbo);
    glViewport(0, 0, to->w, to->h);
    if (add) {
        glEnable(GL_BLEND);
    } else {
        const GLenum a = GL_COLOR_ATTACHMENT0;
        glDisable(GL_BLEND);
        glInvalidateFramebuffer(GL_FRAMEBUFFER, 1, &a);      /* every pixel is about to be written */
    }
    glUseProgram(p);
    glBindTexture(GL_TEXTURE_2D, from->tex);
    glUniform2f(e, 1.0f / (float)from->w, 1.0f / (float)from->h);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}

void room_render(const room_scene *s, double t)
{
    if (!R.ok) return;
    camera(t);
    env_push(s, t);
    build_scene(s);

    glBindFramebuffer(GL_FRAMEBUFFER, R.hdr.fbo);
    glViewport(0, 0, R.hdr.w, R.hdr.h);
    glClearColor(0, 0, 0, 0);
    glClear(GL_COLOR_BUFFER_BIT);
    glEnable(GL_BLEND);
    glBlendFunc(GL_ONE, GL_ONE);                              /* light adds */

    float xy[ROOM_SPK][2] = { { 0 } }, col[ROOM_SPK][3] = { { 0 } };
    for (int i = 0; i < s->n; i++) {
        gfx_rgba c = hot(s->spk[i].col, 0.62f);
        xy[i][0] = s->spk[i].x; xy[i][1] = s->spk[i].z;
        col[i][0] = c.r; col[i][1] = c.g; col[i][2] = c.b;
    }
    glUseProgram(R.p_floor);
    glUniformMatrix4fv(R.f_vp, 1, GL_FALSE, R.m);
    glUniform1f(R.f_t, (float)fmod(t, ROOM_WRAP_S));
    glUniform1i(R.f_n, s->n);
    glUniform2fv(R.f_spk, ROOM_SPK, &xy[0][0]);
    glUniform3fv(R.f_col, ROOM_SPK, &col[0][0]);
    glBindVertexArray(R.va_floor);
    glDrawArrays(GL_POINTS, 0, POINTS);

    glUseProgram(R.p_quad);
    glBindVertexArray(R.va_quad);
    glBindBuffer(GL_ARRAY_BUFFER, R.vb_quad);
    glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)((size_t)R.nv * sizeof(vert)), R.v, GL_STREAM_DRAW);
    glDrawArrays(GL_TRIANGLES, 0, R.nv);

    glBindVertexArray(R.va_none);
    for (int i = 0; i < NMIP; i++) blur_pass(R.p_down, R.d_e, &R.mip[i], i ? &R.mip[i - 1] : &R.hdr, false);
    for (int i = NMIP - 2; i >= 0; i--) blur_pass(R.p_up, R.u_e, &R.mip[i], &R.mip[i + 1], true);
    gl_restore();
}

void room_composite(void)
{
    if (!R.ok) return;
    glDisable(GL_BLEND);
    glUseProgram(R.p_comp);
    glUniformMatrix4fv(R.c_mvp, 1, GL_FALSE, gfx_mvp());
    glActiveTexture(GL_TEXTURE1);
    glBindTexture(GL_TEXTURE_2D, R.mip[0].tex);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, R.hdr.tex);
    glBindVertexArray(R.va_none);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    gl_restore();
}

bool room_ok(void) { return R.ok; }

void room_counters_take(unsigned long *cols, unsigned long *gaps)
{
    *cols = R.cols; *gaps = R.gaps;
    R.cols = R.gaps = 0;
}

static bool build(void)
{
    const char *ver = (const char *)glGetString(GL_VERSION);
    if (!ver || !strstr(ver, "OpenGL ES 3")) {
        fprintf(stderr, "display: room: needs OpenGL ES 3, this is %s\n", ver ? ver : "unknown");
        return false;
    }
    if (!(R.p_floor = program("floor", V_FLOOR, F_FLOOR)) || !(R.p_quad = program("quad", V_QUAD, F_QUAD)) ||
        !(R.p_down = program("down", V_FULL, F_DOWN)) || !(R.p_up = program("up", V_FULL, F_UP)) ||
        !(R.p_comp = program("composite", V_COMP, F_COMP)))
        return false;
    R.f_vp = glGetUniformLocation(R.p_floor, "vp");
    R.f_t = glGetUniformLocation(R.p_floor, "t");
    R.f_n = glGetUniformLocation(R.p_floor, "n");
    R.f_spk = glGetUniformLocation(R.p_floor, "spk");
    R.f_col = glGetUniformLocation(R.p_floor, "col");
    R.d_e = glGetUniformLocation(R.p_down, "e");
    R.u_e = glGetUniformLocation(R.p_up, "e");
    R.c_mvp = glGetUniformLocation(R.p_comp, "mvp");
    glUseProgram(R.p_comp);
    glUniform1i(glGetUniformLocation(R.p_comp, "b"), 1);

    /* The floor: a sunflower spiral, so the dots are evenly spread and make no rows. */
    float *p = malloc((size_t)POINTS * 3 * sizeof *p);
    R.v = malloc(MAXV * sizeof *R.v);
    if (!p || !R.v) { free(p); return false; }
    unsigned h = 1;
    for (int i = 0; i < POINTS; i++) {
        float r = 0.0475f * sqrtf((float)i), a = (float)fmod((double)i * 2.39996323, 6.283185307179586);
        h = h * 1664525u + 1013904223u;
        p[i * 3] = r * cosf(a); p[i * 3 + 1] = r * sinf(a); p[i * 3 + 2] = (float)(h >> 8) / 16777216.0f;
    }
    glGenVertexArrays(1, &R.va_floor);
    glBindVertexArray(R.va_floor);
    glGenBuffers(1, &R.vb_floor);
    glBindBuffer(GL_ARRAY_BUFFER, R.vb_floor);
    glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)((size_t)POINTS * 3 * sizeof *p), p, GL_STATIC_DRAW);
    glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, 0, NULL);
    glEnableVertexAttribArray(0);
    free(p);
    glGenVertexArrays(1, &R.va_quad);
    glBindVertexArray(R.va_quad);
    glGenBuffers(1, &R.vb_quad);
    glBindBuffer(GL_ARRAY_BUFFER, R.vb_quad);
    static const int size[3] = { 4, 3, 3 }, off[3] = { 0, 4, 7 };
    for (GLuint i = 0; i < 3; i++) {
        glVertexAttribPointer(i, size[i], GL_FLOAT, GL_FALSE, sizeof(vert), (void *)((size_t)off[i] * sizeof(float)));
        glEnableVertexAttribArray(i);
    }
    glGenVertexArrays(1, &R.va_none);

    glGenTextures(1, &R.envt);
    glBindTexture(GL_TEXTURE_2D, R.envt);
    glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA16F, ROOM_COLS, ROOM_SPK);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    bool ok = make_target(&R.hdr, AND_PANEL_W, AND_PANEL_H);
    for (int i = 0; i < NMIP; i++) ok = ok && make_target(&R.mip[i], AND_PANEL_W >> (i + 1), AND_PANEL_H >> (i + 1));
    if (!ok) fprintf(stderr, "display: room: this GPU will not render to R11F_G11F_B10F\n");
    return ok;
}

bool room_init(int fb_w, int fb_h)
{
    R.fbw = fb_w; R.fbh = fb_h;
    while (glGetError() != GL_NO_ERROR) { }
    bool ok = R.ok = build();
    if (ok) {
        static const room_scene empty;
        room_render(&empty, 0.0);
        memset(&R.clk, 0, sizeof R.clk);
        R.cols = 0;
        GLenum e = glGetError();
        if (e != GL_NO_ERROR) { fprintf(stderr, "display: room: GL error 0x%x in the trial frame\n", e); ok = false; }
    }
    gl_restore();
    return R.ok = ok;
}

/* Off-screen GLES benchmark of the ROOM concept, on the Pi's render node. Never touches the display.
 *
 *   roombench speed                     GPU time per frame for several settings, unpaced
 *   roombench paced POINTS FPS SECS     one setting at a steady rate, as the panel would run it
 *   roombench watch SECS                samples /proc/asound: lowest DAC fill, stream restarts
 *   roombench shot OUT.ppm              one frame, to prove the thing being timed is the picture
 *
 * cc -O2 -o roombench roombench.c -lEGL -lGLESv2 -lgbm -lm */
#define _GNU_SOURCE
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl31.h>
#include <fcntl.h>
#include <gbm.h>
#include <glob.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#define W 1280
#define H 720
#define NT 512 /* envelope history, columns at 60 Hz */
#define MAXQ 6000

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }
static double cpu(void) { struct rusage r; getrusage(RUSAGE_SELF, &r); return r.ru_utime.tv_sec + r.ru_stime.tv_sec + (r.ru_utime.tv_usec + r.ru_stime.tv_usec) * 1e-6; }
static int cmp(const void *a, const void *b) { double d = *(double *)a - *(double *)b; return d < 0 ? -1 : d > 0; }

static const char *VF = "#version 310 es\nprecision highp float; precision highp sampler2D;\n"
"layout(location=0) in vec3 p; uniform mat4 vp; uniform float t; uniform vec4 spk[8]; uniform vec3 col[8]; uniform sampler2D env; out vec3 c;\n"
"void main(){ float h=0.0; vec3 s=vec3(0.0); float r=length(p.xy);\n"
" for(int i=0;i<8;i++){ float d=distance(p.xy,spk[i].xy); float tau=t-d/4.2; float at=1.0/(1.0+0.42*d);\n"
"  vec3 e=textureLod(env,vec2(tau*60.0/512.0,(float(i)+0.5)/8.0),0.0).rgb;\n"
"  float wl=sin(-tau*15.12), wm=sin(-tau*46.2); h+=at*(e.r*wl*0.62+e.g*wm*0.26);\n"
"  float cr=0.30+0.70*smoothstep(-0.2,1.0,wl*e.r+wm*e.g);\n"
"  float sp=e.b*e.b*step(0.93,fract(sin((p.z*977.0+floor(tau*24.0)*7.13)*12.9898)*43758.5453))*3.5;\n"
"  s+=col[i]*at*((e.r*0.7+e.g*1.1)*cr+sp); }\n"
" float edge=1.0-smoothstep(6.4,10.0,r); float lum=0.5+p.z*0.8; gl_Position=vp*vec4(p.x,h,p.y,1.0);\n"
" float px=360.0/0.38386/max(gl_Position.w,0.05); float sz=max(0.019*px,0.75); gl_PointSize=2.0*sz;\n"
" c=(vec3(0.020,0.034,0.042)*lum+s*lum*(1.0+2.2*max(h,0.0)))*edge*min(1.0,0.019*px/0.75)*2.1; }\n";
static const char *FF = "#version 310 es\nprecision mediump float; in vec3 c; out vec4 o; void main(){ vec2 q=gl_PointCoord*2.0-1.0; o=vec4(c*exp(-dot(q,q)*2.6),0.0); }\n";
static const char *VQ = "#version 310 es\nprecision highp float; layout(location=0) in vec4 p; layout(location=1) in vec4 c; layout(location=2) in vec3 u; out vec4 vc; out vec3 vu; void main(){ gl_Position=p; vc=c; vu=u; }\n";
static const char *FQ = "#version 310 es\nprecision mediump float; in vec4 vc; in vec3 vu; out vec4 o; void main(){ float d=dot(vu.xy,vu.xy); float a = vu.z<0.5 ? 1.0 : max(exp(-d*5.0)-0.0067,0.0); o=vc*a; }\n";
static const char *VS = "#version 310 es\nprecision highp float; out vec2 uv; void main(){ vec2 q=vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2)); uv=q; gl_Position=vec4(q*2.0-1.0,0.0,1.0); }\n";
static const char *FD = "#version 310 es\nprecision mediump float; in highp vec2 uv; uniform sampler2D a; uniform highp vec2 e; out vec4 o; void main(){ vec4 s=texture(a,uv)*4.0; s+=texture(a,uv+e)+texture(a,uv-e)+texture(a,uv+vec2(e.x,-e.y))+texture(a,uv+vec2(-e.x,e.y)); o=min(s/8.0,vec4(40.0)); }\n";
static const char *FU = "#version 310 es\nprecision mediump float; in highp vec2 uv; uniform sampler2D a; uniform highp vec2 e; out vec4 o; void main(){ highp vec2 h=e*0.5; o=(texture(a,uv+h)+texture(a,uv-h)+texture(a,uv+vec2(h.x,-h.y))+texture(a,uv+vec2(-h.x,h.y)))*0.25; }\n";
static const char *FC = "#version 310 es\nprecision highp float; in vec2 uv; uniform sampler2D a; uniform sampler2D b; out vec4 o; void main(){ vec2 v=uv-0.5; vec3 c=texture(a,uv).rgb+texture(b,uv).rgb*0.24;\n"
" c=c*(1.0-0.85*dot(v,v))+vec3(0.0043,0.0052,0.0061); float m=max(c.r,max(c.g,c.b)); float t=1.0-exp(-m); c=mix(c*t/max(m,1e-5),vec3(t),smoothstep(1.5,9.0,m)*0.7);\n"
" c=1.055*pow(c,vec3(1.0/2.4))-0.055; float n=fract(sin(dot(gl_FragCoord.xy,vec2(12.9898,78.233)))*43758.5453); o=vec4(c+(n-0.5)/255.0,1.0); }\n";

static GLuint prog(const char *v, const char *f) {
    GLuint p = glCreateProgram(); const char *s[2] = { v, f }; char log[2048]; GLint ok;
    for (int i = 0; i < 2; i++) { GLuint o = glCreateShader(i ? GL_FRAGMENT_SHADER : GL_VERTEX_SHADER); glShaderSource(o, 1, &s[i], 0); glCompileShader(o); glGetShaderiv(o, GL_COMPILE_STATUS, &ok); if (!ok) { glGetShaderInfoLog(o, 2048, 0, log); fprintf(stderr, "%s\n", log); exit(1); } glAttachShader(p, o); }
    glLinkProgram(p); glGetProgramiv(p, GL_LINK_STATUS, &ok); if (!ok) { glGetProgramInfoLog(p, 2048, 0, log); fprintf(stderr, "%s\n", log); exit(1); }
    return p;
}
typedef struct { GLuint tex, fbo; int w, h; } rt;
static rt target(int w, int h, GLenum fmt) {
    rt r = { .w = w, .h = h }; glGenTextures(1, &r.tex); glBindTexture(GL_TEXTURE_2D, r.tex); glTexStorage2D(GL_TEXTURE_2D, 1, fmt, w, h);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR); glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE); glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glGenFramebuffers(1, &r.fbo); glBindFramebuffer(GL_FRAMEBUFFER, r.fbo); glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, r.tex, 0);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) { fprintf(stderr, "format 0x%x not renderable\n", fmt); exit(1); }
    return r;
}
static GLuint pf, pq, pd, pu, pc, vf, vbf, vq, vbq, envt; static rt out;
static float M[16]; static const float SP[8][2] = {{-2.5,-4.33},{2.5,-4.33},{0,-5},{-1.35,-4.75},{-2.5,4.33},{2.5,4.33},{-5,0},{5,0}};
static const float CO[8][3] = {{.03,.35,.32},{.03,.35,.32},{.35,.54,.5},{.5,.07,.05},{.5,.27,.05},{.5,.27,.05},{.06,.23,.5},{.06,.23,.5}};
typedef struct { float p[4], c[4], u[3]; } vert; static vert *V; static int nv;

static void env_at(int col, float px[8][4]) { /* a beat per speaker, so the floor always has work to do */
    for (int s = 0; s < 8; s++) { float t = col / 60.0f, ph = fmodf(t * 1.6f + s * 0.21f, 1.0f); px[s][0] = 0.75f * expf(-3.0f * ph); px[s][1] = 0.65f * expf(-5.0f * fmodf(ph * 2.0f, 1.0f)); px[s][2] = 0.6f * expf(-9.0f * fmodf(ph * 4.0f, 1.0f)); px[s][3] = 1; }
}
static void xf(const float *w, float *o) { for (int i = 0; i < 4; i++) o[i] = M[i] * w[0] + M[4 + i] * w[1] + M[8 + i] * w[2] + M[12 + i]; }
static void quad(const float w[3], float hx, float hy, float r, float g, float b, float kind) { /* camera-facing, sizes in world units, additive */
    float c[4]; xf(w, c); static const float q[6][2] = {{-1,-1},{-1,1},{1,-1},{1,-1},{-1,1},{1,1}};
    if (nv + 6 > MAXQ * 6) return;
    for (int i = 0; i < 6; i++) V[nv++] = (vert){ { c[0] + q[i][0] * hx / .38386f * H / W, c[1] + q[i][1] * hy / .38386f, 0, c[3] }, { r, g, b, 0 }, { q[i][0], q[i][1], kind } };
}
static void scene(float t) {
    float e[8][4]; env_at((int)(t * 60), e); nv = 0;
    for (int s = 0; s < 8; s++) for (int b = 0; b < (s == 3 ? 8 : 24); b++) for (int m = 0; m < 2; m++) { float v = e[s][b * 3 / 24] * .8f + .1f, w[3] = { SP[s][0], (m ? -1 : 1) * (.16f + b * .112f), SP[s][1] }, k = m ? .1f : 1.f; quad(w, .3f, .041f, v * k * 1.2f, v * k, .3f * k, 0); }
    for (int s = 0; s < 8; s++) { float w[3] = { SP[s][0], 1.1f, SP[s][1] }, k = .3f + e[s][0]; quad(w, 2.5f, 2.5f, CO[s][0] * k, CO[s][1] * k, CO[s][2] * k, 1); }
    for (int s = 0; s < 8; s++) for (int k = 0; k < 96; k++) { float a = k * .06545f, r = .5f + (k / 48) * .5f, w[3] = { SP[s][0] + cosf(a * 2) * r, .05f, SP[s][1] + sinf(a * 2) * r }; quad(w, .03f, .015f, CO[s][0], CO[s][1], CO[s][2], 0); }
    for (int k = 0; k < 700; k++) { float a = k * .00898f, r = 2.5f + .8f * sinf(a * 7 + t), w[3] = { cosf(a) * r, .1f, sinf(a) * r }; quad(w, .025f, .02f, .1f, .9f, .8f, 0); }
}
static void full(GLuint p, rt *d, rt *s, int add) { glBindFramebuffer(GL_FRAMEBUFFER, d->fbo); glViewport(0, 0, d->w, d->h); if (add) glEnable(GL_BLEND); else { glDisable(GL_BLEND); GLenum a = GL_COLOR_ATTACHMENT0; glInvalidateFramebuffer(GL_FRAMEBUFFER, 1, &a); }
    glUseProgram(p); glActiveTexture(GL_TEXTURE0); glBindTexture(GL_TEXTURE_2D, s->tex); glUniform2f(glGetUniformLocation(p, "e"), 1.f / s->w, 1.f / s->h); glDrawArrays(GL_TRIANGLES, 0, 3); }
static void frame(float t, int points, int nmip, rt *hdr, rt *mip) {
    float px[8][4]; int col = (int)(t * 60); env_at(col, px); glActiveTexture(GL_TEXTURE0); glBindTexture(GL_TEXTURE_2D, envt); glTexSubImage2D(GL_TEXTURE_2D, 0, col % NT, 0, 1, 8, GL_RGBA, GL_FLOAT, px);
    scene(t);
    glBindBuffer(GL_ARRAY_BUFFER, vbq); glBufferData(GL_ARRAY_BUFFER, nv * sizeof(vert), V, GL_STREAM_DRAW);
    glBindFramebuffer(GL_FRAMEBUFFER, hdr->fbo); glViewport(0, 0, W, H); glClearColor(0, 0, 0, 0); glClear(GL_COLOR_BUFFER_BIT); glEnable(GL_BLEND); glBlendFunc(GL_ONE, GL_ONE);
    if (points) { glUseProgram(pf); glUniform1f(glGetUniformLocation(pf, "t"), t); glBindVertexArray(vf); glDrawArrays(GL_POINTS, 0, points); }
    glUseProgram(pq); glBindVertexArray(vq); glDrawArrays(GL_TRIANGLES, 0, nv);
    for (int i = 0; i < nmip; i++) full(pd, &mip[i], i ? &mip[i - 1] : hdr, 0);
    for (int i = nmip - 2; i >= 0; i--) full(pu, &mip[i], &mip[i + 1], 1);
    glActiveTexture(GL_TEXTURE1); glBindTexture(GL_TEXTURE_2D, nmip ? mip[0].tex : hdr->tex); full(pc, &out, hdr, 0);
}
static void points(int n) { float *p = malloc(n * 12); srand(1); for (int i = 0; i < n; i++) { float r = 10.f * sqrtf((float)i / n), a = i * 2.39996323f; p[i * 3] = r * cosf(a); p[i * 3 + 1] = r * sinf(a); p[i * 3 + 2] = rand() / (float)RAND_MAX; } glBindBuffer(GL_ARRAY_BUFFER, vbf); glBufferData(GL_ARRAY_BUFFER, n * 12, p, GL_STATIC_DRAW); free(p); }

static int watch(double secs) {
    /* trigger_time changes whenever a stream is stopped and started again, i.e. on every healed xrun */
    glob_t g; glob("/proc/asound/card*/pcm*/sub*/status", 0, 0, &g); struct { char trig[64]; long lo, hi, amax; int run, restarts; } s[64]; memset(s, 0, sizeof s);
    double t0 = now(); long n = 0; int cnt = g.gl_pathc < 64 ? g.gl_pathc : 64;
    while (now() - t0 < secs) {
        for (int i = 0; i < cnt; i++) {
            if (n && !s[i].run && n % 100) continue; /* closed streams: look twice a second */
            char b[600]; int f = open(g.gl_pathv[i], O_RDONLY); if (f < 0) continue; int k = read(f, b, 599); close(f); if (k <= 0) continue; b[k] = 0;
            char *q = strstr(b, "trigger_time:"), *d = strstr(b, "delay"), *a = strstr(b, "avail "); if (!q || !d || !strstr(b, "RUNNING")) { if (s[i].run) { s[i].restarts++; s[i].run = 0; } continue; }
            char tr[64] = ""; sscanf(q, "trigger_time: %63s", tr); long v = atol(strchr(d, ':') + 1), av = a ? atol(strchr(a, ':') + 1) : 0;
            if (!s[i].run || !s[i].trig[0]) { s[i].lo = s[i].hi = v; } else if (strcmp(tr, s[i].trig)) s[i].restarts++;
            strcpy(s[i].trig, tr); s[i].run = 1; if (v < s[i].lo) s[i].lo = v; if (v > s[i].hi) s[i].hi = v; if (av > s[i].amax) s[i].amax = av;
        }
        n++; struct timespec z = { 0, 5000000 }; nanosleep(&z, 0);
    }
    int total = 0; for (int i = 0; i < cnt; i++) total += s[i].restarts;
    printf("watch: %ld samples, stream restarts %d", n, total);
    for (int i = 0; i < cnt; i++) if (strstr(g.gl_pathv[i], "/card0/") && s[i].run) printf(" | %.18s delay %ld..%ld", g.gl_pathv[i] + 13, s[i].lo, s[i].hi);
    for (int i = 0; i < cnt; i++) if (s[i].restarts) printf(" | RESTARTED %s x%d", g.gl_pathv[i], s[i].restarts);
    puts(""); return 0;
}

int main(int c, char **v) {
    if (c > 2 && !strcmp(v[1], "watch")) return watch(atof(v[2]));
    int fd = open("/dev/dri/renderD128", O_RDWR); struct gbm_device *gb = gbm_create_device(fd);
    EGLDisplay d = eglGetPlatformDisplay(EGL_PLATFORM_GBM_KHR, gb, 0); EGLint ma, mi; if (!eglInitialize(d, &ma, &mi)) { fprintf(stderr, "no EGL\n"); return 1; }
    eglBindAPI(EGL_OPENGL_ES_API); EGLint ca[] = { EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 1, EGL_NONE }; EGLContext x = eglCreateContext(d, EGL_NO_CONFIG_KHR, EGL_NO_CONTEXT, ca);
    if (!eglMakeCurrent(d, EGL_NO_SURFACE, EGL_NO_SURFACE, x)) { fprintf(stderr, "no context\n"); return 1; }
    fprintf(stderr, "%s | %s\n", glGetString(GL_RENDERER), glGetString(GL_VERSION));
    if (strstr((char *)glGetString(GL_RENDERER), "llvmpipe")) { fprintf(stderr, "software renderer: refusing\n"); return 1; }
    V = malloc(MAXQ * 6 * sizeof(vert)); pf = prog(VF, FF); pq = prog(VQ, FQ); pd = prog(VS, FD); pu = prog(VS, FU); pc = prog(VS, FC);
    float el = .56f, D = 14.6f, ey[3] = { 0, .35f + sinf(el) * D, .35f + cosf(el) * D }, f[3] = { 0, -sinf(el), -cosf(el) }, u[3] = { 0, cosf(el), -sinf(el) }, sy = 1 / .38386f, sx = sy * H / W; /* column major */
    float R[3] = { 1, 0, 0 }; for (int i = 0; i < 3; i++) { M[i * 4] = R[i] * sx - .17f * f[i]; M[i * 4 + 1] = u[i] * sy; M[i * 4 + 2] = 0; M[i * 4 + 3] = f[i]; }
    float fe = -(f[0] * ey[0] + f[1] * ey[1] + f[2] * ey[2]), ue = -(u[1] * ey[1] + u[2] * ey[2]); M[12] = -.17f * fe; M[13] = ue * sy; M[14] = 0; M[15] = fe;
    glGenVertexArrays(1, &vf); glGenBuffers(1, &vbf); glBindVertexArray(vf); points(90000); glVertexAttribPointer(0, 3, GL_FLOAT, 0, 12, 0); glEnableVertexAttribArray(0);
    glGenVertexArrays(1, &vq); glGenBuffers(1, &vbq); glBindVertexArray(vq); glBindBuffer(GL_ARRAY_BUFFER, vbq); for (int i = 0; i < 3; i++) { glVertexAttribPointer(i, i < 2 ? 4 : 3, GL_FLOAT, 0, sizeof(vert), (void *)(size_t)(i * 16)); glEnableVertexAttribArray(i); }
    glGenTextures(1, &envt); glActiveTexture(GL_TEXTURE0); glBindTexture(GL_TEXTURE_2D, envt); glTexStorage2D(GL_TEXTURE_2D, 1, GL_RGBA16F, NT, 8); glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR); glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    for (int i = 0; i < NT; i++) { float px[8][4]; env_at(i, px); glTexSubImage2D(GL_TEXTURE_2D, 0, i, 0, 1, 8, GL_RGBA, GL_FLOAT, px); }
    glUseProgram(pf); glUniformMatrix4fv(glGetUniformLocation(pf, "vp"), 1, 0, M); float s4[8][4] = { 0 }; for (int i = 0; i < 8; i++) { s4[i][0] = SP[i][0]; s4[i][1] = SP[i][1]; } glUniform4fv(glGetUniformLocation(pf, "spk"), 8, &s4[0][0]); glUniform3fv(glGetUniformLocation(pf, "col"), 8, &CO[0][0]);
    glUseProgram(pc); glUniform1i(glGetUniformLocation(pc, "b"), 1);
    out = target(W, H, GL_RGBA8); rt hdr[2], mip[2][3]; GLenum fm[2] = { GL_R11F_G11F_B10F, GL_RGBA16F };
    for (int k = 0; k < 2; k++) { hdr[k] = target(W, H, fm[k]); for (int i = 0; i < 3; i++) mip[k][i] = target(W >> (i + 1), H >> (i + 1), fm[k]); }
    if (!strcmp(v[1], "speed")) {
        struct { const char *n; int p, m, f; } T[] = { {"no floor, glow 3", 0, 3, 0}, {"30k, glow 3", 30000, 3, 0}, {"45k, glow 3", 45000, 3, 0}, {"60k, glow 3", 60000, 3, 0}, {"90k, glow 3", 90000, 3, 0}, {"45k, no glow", 45000, 0, 0}, {"45k, glow 3, 16-bit", 45000, 3, 1} };
        for (unsigned i = 0; i < sizeof T / sizeof *T; i++) { static double ms[4000]; int n = 0; double t0; points(T[i].p ? T[i].p : 1); for (int k = 0; k < 10; k++) frame(10 + k / 60.f, T[i].p, T[i].m, &hdr[T[i].f], mip[T[i].f]); glFinish(); t0 = now(); double c0 = cpu();
            while (now() - t0 < 2.0 && n < 4000) { double a = now(); frame(10 + n / 60.f, T[i].p, T[i].m, &hdr[T[i].f], mip[T[i].f]); glFinish(); ms[n++] = (now() - a) * 1e3; }
            double c1 = (cpu() - c0) * 1e3 / n; qsort(ms, n, sizeof *ms, cmp); printf("%-22s median %5.2f ms  p99 %5.2f  max %5.2f  cpu %4.2f ms/frame  err 0x%x\n", T[i].n, ms[n / 2], ms[n * 99 / 100], ms[n - 1], c1, glGetError()); fflush(stdout); }
    } else if (!strcmp(v[1], "paced") && c > 4) {
        int p = atoi(v[2]), n = 0, miss = 0; double per = 1 / atof(v[3]), secs = atof(v[4]); points(p); int N = secs / per + 2; double *ms = malloc(N * sizeof *ms), t0 = now(), c0 = cpu();
        while (n < N - 2) { double due = t0 + n * per, w = due - now(); if (w > 0) { struct timespec z = { (time_t)w, (long)((w - (time_t)w) * 1e9) }; nanosleep(&z, 0); } double a = now(); frame(10 + n * per, p, 3, &hdr[0], mip[0]); glFinish(); double e = now(); ms[n++] = (e - a) * 1e3; if (e > due + per) miss++; }
        double dt = now() - t0, cc = cpu() - c0; qsort(ms, n, sizeof *ms, cmp); printf("paced %d pts: %.1f fps, frame median %.2f p99 %.2f max %.2f ms, late %d of %d, cpu %.1f%% of a core\n", p, n / dt, ms[n / 2], ms[n * 99 / 100], ms[n - 1], miss, n, 100 * cc / dt);
    } else if (!strcmp(v[1], "shot") && c > 2) {
        points(45000); for (int k = 0; k < 60; k++) frame(12 + k / 60.f, 45000, 3, &hdr[0], mip[0]); unsigned char *b = malloc(W * H * 4); glBindFramebuffer(GL_FRAMEBUFFER, out.fbo); glReadPixels(0, 0, W, H, GL_RGBA, GL_UNSIGNED_BYTE, b); FILE *o = fopen(v[2], "wb"); fprintf(o, "P6 %d %d 255\n", W, H); for (int y = H - 1; y >= 0; y--) for (int i = 0; i < W; i++) fwrite(b + (y * W + i) * 4, 1, 3, o); fclose(o); printf("err 0x%x\n", glGetError());
    }
    return 0;
}

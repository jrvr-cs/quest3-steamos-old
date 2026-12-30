import re
import subprocess
import sys
import tempfile

root = sys.argv[1]
s = open(f'{root}/image/src/layer/q2warp.comp').read()
drv = open(f'{root}/image/src/hmd/driver_q2hmd.cpp').read()
lay = open(f'{root}/image/src/layer/q2vrdisplay.c').read()
body = s[s.index('float lut_at('):s.index('vec3 srgb_encode')] + s[s.index('vec3 from3('):s.index('uint colour3')]
for a in ('vec2', 'vec3'): body = re.sub(r'\b%s\(' % a, 'mk%s(' % a[-1], body)
body = re.sub(r'\bcr10\b', 'cr10s', body)
body = body.replace('float(', 'mkf(').replace('int(x)', '(int)(x)')
q3k = drv[drv.index('static const float Q3_K[11]'):drv.index('// panel position (eye canvas px')].replace('QUEST3 ? Q3_K : LA', 'Q3_K')
qd = drv[drv.index('static void quest3_distort('):drv.index('static int OLDLENS')]
tab = lay[lay.index('#define TW_RSQ'):lay.index('// rot[eye][row][col]')]
c = r'''
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
typedef float vec2 __attribute__((ext_vector_type(2))); typedef float vec3 __attribute__((ext_vector_type(3))); typedef float vec4 __attribute__((ext_vector_type(4)));
typedef int ivec2 __attribute__((ext_vector_type(2))); typedef int ivec4 __attribute__((ext_vector_type(4)));
static float mkf(float x){return x;} static vec2 mk2(float a,float b){return (vec2){a,b};} static vec2 mk2(float a){return (vec2){a,a};} static vec2 mk2(ivec2 a){return (vec2){(float)a.x,(float)a.y};}
static vec3 mk3(float a,float b,float c){return (vec3){a,b,c};} static vec3 mk3(float a){return (vec3){a,a,a};} static vec3 mk3(vec2 a,float c){return (vec3){a.x,a.y,c};}
static float dot(vec2 a,vec2 b){return a.x*b.x+a.y*b.y;} static float dot(vec3 a,vec3 b){return a.x*b.x+a.y*b.y+a.z*b.z;} static float length(vec2 a){return sqrtf(dot(a,a));}
static float clamp(float x,float a,float b){return x<a?a:x>b?b:x;} static float mix(float a,float b,float t){return a+(b-a)*t;}
static struct { vec4 rot[6]; ivec4 dim; vec4 lens; ivec4 flags; vec4 canvas; } p; static struct { float v[2048]; } lut;
static int envi(const char*,int d){return !d?1:d;}
''' + body + q3k + '''
static float Q3_IN=144,Q3_FPX=1448,Q3_UPPX=0,Q3_SIN,Q3_COS,T_OUT=1.3764f*1.1f,T_IN=.8391f*1.1f,T_UP=.9657f*1.1f,T_DN=1.4281f*1.1f;
''' + qd + tab + r'''
static void tang(int eye,float gx,float gy,float t[2]){ float uv[2]; float u=(gx-(eye?0:1648))/1648,v=gy/1764; quest3_distort(eye,u,v,uv);
  float l=eye==0?-T_OUT:-T_IN,r=eye==0?T_IN:T_OUT; t[0]=l+uv[0]*(r-l); t[1]=uv[1]*(T_UP+T_DN)-T_UP; }
int main(){
  float a=21*M_PI/180; Q3_SIN=sinf(a);Q3_COS=cosf(a);
  p.dim=(ivec4){3296,1764,3296,0}; p.lens=(vec4){1448,144,0,0}; p.flags=(ivec4){0,0,1,1}; tw_lut(lut.v); p.canvas=(vec4){2064,2208,TW_RSQ,tw_tmax()};
  double worst=0,worstid=0,lin=0; long n=0,blank=0,far=0; srand(1);
  for(int tr=0;tr<60;tr++){
    double w[3]; for(int i=0;i<3;i++) w[i]=tr?((rand()%2001)-1000)/1000.0*0.06:0;
    double th=sqrt(w[0]*w[0]+w[1]*w[1]+w[2]*w[2])+1e-15, k[3]={w[0]/th,w[1]/th,w[2]/th}, C=cos(th),S=sin(th),R[3][3];
    for(int i=0;i<3;i++)for(int j=0;j<3;j++){ double e=(i==j)?0:((j-i+3)%3==1?-k[3-i-j]:k[3-i-j]); R[i][j]=(i==j?C:0)+(1-C)*k[i]*k[j]+S*e; }
    for(int e=0;e<2;e++)for(int i=0;i<3;i++)p.rot[e*3+i]=(vec4){(float)R[i][0],(float)R[i][1],(float)R[i][2],0};
    p.rot[0].w=cosf(a); p.rot[1].w=sinf(a);
    for(int gy=2;gy<1764;gy+=37)for(int gx=0;gx<3296;gx+=4*13){
      int eye=gx<1648; vec3 f=from3((ivec2){gx,gy}), g=from3((ivec2){gx+3,gy}), m=from3((ivec2){gx+1,gy});
      float t[2]; tang(eye,gx+.5f,gy+.5f,t);
      if(f.z<0||g.z<0||m.z<0){blank++;continue;}
      vec3 l=f+(g-f)/3.0f; double li=hypot((l.x-m.x)*3296,(l.y-m.y)*1764);
      float s[2]; tang(eye,f.x*3296,f.y*1764,s);
      double d[3]={t[0],-t[1],-1},o[3]; for(int i=0;i<3;i++)o[i]=R[i][0]*d[0]+R[i][1]*d[1]+R[i][2]*d[2];
      double ex=o[0]/-o[2],ey=-o[1]/-o[2]; double er=hypot(ex-s[0],ey-s[1])*700;
      bool edge=f.x*3296-(eye?0:1648)<1.0||f.x*3296-(eye?0:1648)>1647.0;
      if(edge||g.x*3296-(eye?0:1648)<1.0||g.x*3296-(eye?0:1648)>1647.0)continue; lin=std::max(lin,li); far+=li>0.1;
      if(!tr) worstid=std::max(worstid,(double)hypot(f.x*3296-gx-.5,f.y*1764-gy-.5)); else worst=std::max(worst,er); n++;
    } }
  printf("points %ld, outside the picture %ld\nno turn: off by at most %.4f pixels\nturned: direction off by at most %.4f pixels at the middle's density\nin-between pixels off by at most %.4f, by more than 0.1 in %ld places\n",n,blank,worstid,worst,lin,far);
  return worstid>0.05||worst>0.3||lin>1||far>n/1000||n<100000;
}
'''
with tempfile.TemporaryDirectory() as work:
    with open(f"{work}/t.cpp", "w") as f:
        f.write(c)
    subprocess.run(["clang++", "-O1", "-w", "-std=c++17", "-o", f"{work}/t", f"{work}/t.cpp"], check=True)
    sys.exit(subprocess.run([f"{work}/t"]).returncode)

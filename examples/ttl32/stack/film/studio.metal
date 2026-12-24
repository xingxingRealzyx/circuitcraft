#include <metal_stdlib>
using namespace metal;
struct Object {float4 pos,dim,tint,attr,extra;};
struct Frame {float4 eye,target,motion,info,grade,clip;};
struct Vertex {float4 dir,n;};
struct Vary {
    float4 p [[position]];
    float3 world,n,local;
    float3 tint [[flat]];
    float4 params [[flat]];
    float2 uv;
    float dist;
};
constexpr sampler smp(filter::linear, mip_filter::linear, address::clamp_to_edge, max_anisotropy(4));
constexpr sampler linearS(filter::linear, mip_filter::linear, address::clamp_to_edge);
float hash21(float2 p){
    float3 p3=fract(float3(p.xyx)*0.1031);
    p3+=dot(p3,p3.yzx+33.33);
    return fract((p3.x+p3.y)*p3.z);
}
float2 turn(float2 p,float a) {float c=cos(a),s=sin(a);return float2(c*p.x-s*p.y,s*p.x+c*p.y);}
vertex Vary scene(uint id [[vertex_id]],uint ii [[instance_id]],
    const device Vertex *mesh [[buffer(0)]], const device Object *parts [[buffer(1)]],
    constant Frame &f [[buffer(2)]],const device uint *lamps [[buffer(3)]]) {
    Object o=parts[ii];Vertex v=mesh[id];Vary r;
    float3 normal=v.n.xyz;float3 h=o.dim.xyz*.5;
    float round=min(o.attr.x,min(h.x,min(h.y,h.z))*.95);
    float3 q=v.dir.xyz*(h-round)+normal*round;
    int m=int(o.dim.w);
    r.uv=float2(v.dir.x*.5+.5,.5-.5*v.dir.y);
    if(m==7 || m==8) r.uv=float2(.5+v.dir.x*.5,.5-.5*v.dir.z);
    if(m==7){
        float2 g=v.dir.xz;
        q.y+=dot(g,g)*6.0;
        normal=normalize(float3(.13*g.x,-1,.18*g.y));
    }
    if(m==9){
        q=v.dir.xyz*float3(o.dim.x,o.dim.y*.5,o.dim.z);
        normal*=float3(o.dim.x,1,o.dim.z);
    }
    if(m==12){
        q.xz=turn(q.xz,-o.extra.w);normal.xz=turn(normal.xz,-o.extra.w);
    }
    float3 center=o.pos.xyz;
    float3 color=o.tint.rgb;
    float raise=0;
    if(o.pos.w>=0){
        bool single=f.clip.x==f.clip.y;
        float row=single?0:fmod(o.pos.w,15.f);
        center.z-=row*f.motion.y;
        float flying=smoothstep(o.attr.z,o.attr.z+.30,f.motion.z);
        if(o.attr.z>=0 && f.motion.z<-.1)center.z+=3000.;
        if(o.attr.z>=0){
            raise=(1-flying)*o.extra.y;
            center.z+=raise;
            center.x+=.07*raise*sin(o.attr.z*13);
        }
        if(m==9||m==11){
            center.z+=o.extra.y*15.*(1.-smoothstep(12.63,14.20,f.motion.x));
            if(m==9)r.uv.y=o.attr.w<0?1-r.uv.y:r.uv.y;
        }
        float drop=1-smoothstep((14-row)*.045,(14-row)*.045+.34,f.motion.w);
        center.z+=drop*490;
        float a=drop*.11;
        center.xy=turn(center.xy,a);
        if(!single)center.x+=o.pos.w<15?-90.f:90.f;
        q.xy=turn(q.xy,o.attr.y+a);
        normal.xy=turn(normal.xy,o.attr.y+a);
        if(m==4){
            uint i=uint(o.attr.w);
            bool on=f.info.x>=0 && ((lamps[uint(max(0.f,f.info.x))*42+i/32]>>(i%32))&1u);
            color=on ? float3(9.5,.046,.008) : float3(.065,.005,.003);
            if(f.info.x<0)color=float3(.064,.021,.014);
        }
    }else{
        q.xy=turn(q.xy,o.attr.y);normal.xy=turn(normal.xy,o.attr.y);
    }
    float3 world=center+q;
    float3 forward=normalize(f.target.xyz-f.eye.xyz);
    float3 side=normalize(cross(forward,float3(0,0,1)));
    float3 up=cross(side,forward);
    float3 rel=world-f.eye.xyz;
    float depth=dot(rel,forward);
    float2 xy=turn(float2(dot(rel,side),dot(rel,up)),f.grade.w);
    // Reversed, infinite-far Z keeps floating point precision at both scales.
    r.p=float4(xy.x/f.eye.w,xy.y,.12*f.target.w,depth*f.target.w);
    r.world=world;r.n=normal;r.dist=depth;
    r.params=float4(o.dim.w,o.tint.w,o.extra.x,raise);
    r.local=v.dir.xyz;r.tint=color;
    return r;
}
float3 specular(float3 l,float3 n,float3 v,float3 c,float smooth){
    float3 h=normalize(l+v);
    return c*pow(saturate(dot(h,n)),smooth)*saturate(dot(l,n));
}
fragment float4 shade(Vary a [[stage_in]],constant Frame& f [[buffer(0)]],texture2d_array<float> art [[texture(0)]]) {
    float3 n=normalize(a.n), v=normalize(f.eye.xyz-a.world);
    float3 base=a.tint;
    int m=int(round(a.params.x));
    float metal=a.params.y;
    float3 pos=a.world;
    float t=f.motion.x;
    float dirt=mix(.5,hash21(floor(pos.xy*39.+pos.z*11.)),1.-smoothstep(.008,.035,length(fwidth(pos))));
    float2 uv=a.uv;
    float il=.0;
    float3 glow=0;
    if(m==13 || m==14){
        float3 ink=art.sample(smp,uv,uint(round(a.params.z))).rgb;
        float k=m==14 ? uv.y : uv.x;
        float pulse=f.grade.z*1.08-.04-k;
        float sweep=exp(-abs(pulse)*31.);
        float highlight=exp(-abs(pulse)*98.);
        float energy=.92+smoothstep(-.05,.03,pulse)*.72+1.7*sweep;
        if(m==13 && f.motion.x<3.4) energy*=.34;
        glow=ink*energy+ink*float3(.6,.86,1.)*highlight;
        return float4(glow,max(.001,a.dist*.001));
    }else if(m==1 && abs(n.z)>.8){
        float2 edge=abs(uv-.5);
        if(length((edge-.46)*100.)<1.62)discard_fragment();
        float4 ink=art.sample(smp,uv,uint(round(a.params.z)+(n.z<0?1:0)));
        base=ink.rgb;
        metal=ink.a;
        float reveal=smoothstep(0.,.09,f.grade.z-uv.x+.11*sin(uv.y*3.));
        glow+=float3(.07,.85,.98)*metal*max(0.,reveal-smoothstep(0.,.2,f.grade.z-.11-uv.x+.11*sin(uv.y*3.)))*3.;
    } else if (m==2 && n.z>.97){
        float ink=art.sample(smp,uv,uint(round(a.params.z))).r;
        base+=ink*float3(.28,.325,.32);
        if(f.clip.z==16.)glow+=ink*float3(.10,.17,.19);
    } else if(m==3){
        float2 p=pos.xy;
        float z=abs(pos.z+463);
        float d=length(float2(abs(p.x)-90.,p.y));
        base*=.08+.68*smoothstep(52.,159.,d);
        float a1=abs(d-84.);
        glow+=float3(.035,.2,.23)*(1.-smoothstep(0.,1.,a1))*.8;
        float grid=1-smoothstep(0.,.65,min(abs(fract(p.x/32.+.5)-.5),abs(fract(p.y/32.+.5)-.5))*32.);
        glow+=float3(.01,.026,.034)*grid;
        glow+=float3(.055,.003,.001)*exp(-abs(p.y+46.)*.025)*exp(-abs(p.x)*.008)*step(0.,f.info.x);
    }else if(m==4){
        if(base.r>1.)glow=base*(.65+.55*saturate(dot(n,v)));
    }else if(m==5){
        float3 ink=art.sample(smp,uv,uint(round(a.params.z))).rgb;
        float sweep=f.grade.z*1.3-uv.x*.71-uv.y*.32;
        glow=ink*(.12+smoothstep(-.015,.015,sweep)*1.72+3.2*exp(-abs(sweep)*58.));
        base*=.1;
    }else if(m==6){glow=base;}
    else if(m==7){
        float2 st=uv*2-1;
        float2 g=max(abs(st)-float2(.904,.885),0.);
        if(length(g)>.11)discard_fragment();
        float raster=.85+.15*cos(uv.y*480.*6.28318)*(1.-smoothstep(.28,.54,fwidth(uv.y*480.)));
        float3 phosphor=art.sample(smp,uv,uint(max(0.f,f.info.y))).rgb;
        float power=smoothstep(0.,.65,f.info.z);
        float flash=exp(-abs(st.y)*100.)*exp(-abs(f.info.z-.2)*9.);
        float band=.05*sin(uv.y*8.-t*3.);
        glow=phosphor*phosphor*(1.45+band)*raster*power*(1.-.23*dot(st,st));
        glow+=float3(.2,1.,.65)*flash;
        base=float3(.005,.016,.015)+.009*power;
    }else if(m==9){
        float rib=uv.y*50.;
        float cc=cos(6.283185*(rib-.5));
        float aa=1.-smoothstep(.18,.75,fwidth(rib));
        float3 shell=mix(float3(.34,.335,.317),float3(.62,.021,.012),1.-smoothstep(.9,1.12,rib));
        base=shell*(.79+aa*.23*cc);
        n=normalize(n+float3(0,.33*aa*sin(6.283185*rib),0));
        metal=.075;
    }else if(m==8){
        float ink=art.sample(smp,uv,uint(round(a.params.z))).r;
        base=mix(base,float3(.76,.84,.8),ink);
    }
    float3 key=normalize(float3(-.56,-.43,.84));
    float3 fill=normalize(float3(.35,-.95,.32));
    float3 rim=normalize(float3(.7,.55,.35));
    float3 refl=reflect(-v,n);
    float fresnel=pow(1.-saturate(dot(n,v)),3.);
    float3 ambient=float3(.30,.38,.44);
    float3 blue=float3(.30,.79,1.24),gold=float3(1.28,.68,.32);
    float3 k=float3(1.10,1.05,.93);
    float bright=.75+.35*sin(t*2.+pos.x*.024+pos.y*.02);
    float3 diffuse=ambient+k*saturate(dot(n,key))*1.1+blue*saturate(dot(n,fill))*.52+gold*saturate(dot(n,rim))*.70;
    float3 sp=specular(key,n,v,k,60.)*.78+specular(fill,n,v,blue,25.)*.40+specular(rim,n,v,gold,40.)*.75;
    float streak=pow(saturate(1.-abs(refl.z-.29)),38.);
    float soft=pow(saturate(1.-abs(refl.x+.47)),17.);
    sp+=streak*blue*.7+soft*k*.33;
    float3 rgb=base*diffuse*(1.-.62*metal)+sp*mix(float3(.042),base*3.4,metal);
    // Warm moving strip reflection on lead frames and brass.
    float strip=exp(-abs(dot(refl,float3(.63,-.44,.35))-.45*sin(t*.91+pos.x*.033+pos.y*.01))*31.);
    rgb+=metal*strip*float3(.83,.58,.31)*.6;
    if(m==1) rgb*=.73;
    if(m==3){
        float shadow=length((pos.xy-float2(365,60))/float2(215,155));
        rgb*=.35+.65*smoothstep(.88,1.38,shadow);
    }
    rgb+=(.028+.25*metal)*fresnel*blue;
    rgb*=.9+.10*bright;
    rgb*=.955+dirt*.09;
    if(m==7)rgb=rgb*.42+float3(.045,.065,.08)*pow(saturate(1.-abs(uv.x+uv.y*.24-.20)),12.);
    if(m!=3&&m!=5&&m!=7 && pos.z<0 && abs(abs(pos.x)-90.)<70. && abs(pos.y)<60.){
        float interior=smoothstep(0.,21.,50.-max(abs(abs(pos.x)-90.),abs(pos.y)));
        if(pos.z < -6.)rgb*=1.-interior*.49;
        if(f.info.x>=0)rgb+=float3(.09,.001,.001)*exp(-abs(abs(pos.y)-47.)*.7);
    }
    rgb+=glow;
    float haze=exp(-a.dist*.00028);
    return float4(mix(float3(.008,.014,.022),rgb,haze),max(.001,a.dist*.001));
}
struct Screen{float4 p [[position]];float2 uv;};
vertex Screen full(uint id [[vertex_id]]){
    float2 p=float2((id<<1)&2,id&2);
    return {float4(p*2.-1.,0,1),float2(p.x,1.-p.y)};
}
float3 tone(float3 c){return saturate((c*(2.51*c+.03))/(c*(2.43*c+.59)+.14));}
fragment float4 develop(Screen v [[stage_in]],texture2d<float> film [[texture(0)]],texture2d_array<float> art [[texture(1)]],constant Frame& f [[buffer(0)]]){
    float2 uv=v.uv;
    float2 p=uv*2-1;
    float4 raw=film.sample(linearS,uv,level(0));
    float focus=length(f.target.xyz-f.eye.xyz);
    float coc=saturate(abs(raw.a*1000./focus-1.)*f.grade.y);
    float3 rgb=film.sample(linearS,uv,level(.24+2.35*coc)).rgb;
    if(raw.a==0)rgb=float3(.002,.007,.011)*(1.+.75*p.y)+float3(.008,.012,.015)*exp(-2.*length(p-float2(.73,-.19)));
    if(raw.a>0 && raw.a<.83){
        float occ=0.;
        float pix=1./float(film.get_height());
        for(int k=0;k<12;k++){
            float ang=k*2.4;
            float radius=(2.+1.35*k)*pix;
            float2 dp=float2(cos(ang)/f.eye.w,sin(ang))*radius;
            float nz=film.sample(linearS,uv+dp,level(0)).a;
            float ds=(raw.a-nz)/max(.000001,raw.a*radius*2.*f.target.w);
            occ+=smoothstep(.14,.68,ds)*(1.-smoothstep(2.,6.,ds));
        }
        rgb*=1.-.71*occ/12.;
    }
    float3 haze=film.sample(linearS,uv,level(3.)).rgb*.18+film.sample(linearS,uv,level(5.)).rgb*.2+film.sample(linearS,uv,level(7.)).rgb*.14;
    rgb+=max(float3(0),haze-.045)*1.36;
    if(f.info.x>=0&&f.motion.x<36.8){
        float flare=0;
        for(int j=-6;j<=6;j++){
            float red=film.sample(linearS,uv+float2(.014*j,0),level(3.)).r;
            flare+=max(red-1.2,0.)*exp(-abs(float(j))*.47);
        }
        rgb+=float3(.09,.002,.001)*flare;
    }
    rgb*=max(.43,1.-.20*dot(p,p));
    rgb=pow(tone(max(float3(0),rgb*f.grade.x-.0035)),float3(.45455));
    rgb+=(hash21(uv*4136.)-.5)*.005;
    if(f.info.w>=0){
        float4 title=art.sample(linearS,uv,uint(f.info.w));
        rgb=mix(rgb,title.rgb,title.a*fract(f.info.w)*2.);
    }
    return float4(rgb,1.);
}

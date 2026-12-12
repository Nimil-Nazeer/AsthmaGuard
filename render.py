import numpy as np, trimesh, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import band_cad as b, cadquery as cq, tempfile, os

def mesh(shape):
    f=tempfile.mktemp(suffix=".stl"); cq.exporters.export(shape,f,tolerance=0.08,angularTolerance=0.3)
    m=trimesh.load(f); os.remove(f); return m

def draw(ax, m, color, alpha=1.0, light=np.array([0.4,-0.5,0.8])):
    light=light/np.linalg.norm(light)
    shade=0.45+0.55*np.clip(m.face_normals@light,0,1)
    c=np.array(matplotlib.colors.to_rgb(color))
    fc=np.clip(c[None,:]*shade[:,None],0,1)
    pc=Poly3DCollection(m.triangles,facecolors=np.c_[fc,np.full(len(fc),alpha)],edgecolors='none')
    ax.add_collection3d(pc)

def setup(ax, lim, elev, azim):
    ax.set_xlim(*lim[0]); ax.set_ylim(*lim[1]); ax.set_zlim(*lim[2])
    ax.set_box_aspect([lim[i][1]-lim[i][0] for i in range(3)])
    ax.view_init(elev,azim); ax.set_axis_off()

body=b.make_body(); lid=b.make_lid(); plate=b.make_plate()
mb=mesh(body)
# 1. whole printed band
fig=plt.figure(figsize=(12,5)); ax=fig.add_subplot(111,projection='3d')
draw(ax,mb,'#2a9aa5'); setup(ax,[(-45,45),(-145,105),(0,22)],38,-35)
ax.set_title("One-piece TPU body + straps (print flat, as shown)",fontsize=12)
plt.tight_layout(); plt.savefig("out/preview_1_band.png",dpi=130); plt.close()

# 2. cutaway assembly: body cut at y=0 half, components in place
cut=body.intersect(cq.Workplane("XY").box(200,60,60,centered=(True,False,False)).translate((0,-0.01,-5)))
cut=cut.intersect(cq.Workplane("XY").box(90,60,60,centered=(True,True,False)).translate((0,0,-5)))
fig=plt.figure(figsize=(12,7)); ax=fig.add_subplot(111,projection='3d')
draw(ax,mesh(cut),'#2a9aa5')
draw(ax,mesh(plate.translate((0,0,b.Z_L1_TOP)).intersect(cq.Workplane("XY").box(200,60,60,centered=(True,False,False)).translate((0,-0.01,-5)))),'#cfcfcf')
cols={"MAX30102":"#7b2d8e","MPU6050":"#2b59c3","motor":"#b0b0b0","LiPo":"#e3b23c","TP4056":"#3a7bd5","switch":"#333333","ESP32-S3":"#222222"}
for n,p in b.placeholders().items(): draw(ax,mesh(p),cols[n])
draw(ax,mesh(lid.translate((0,0,b.BODY_H+14))),'#5fc4cc',0.9)
setup(ax,[(-42,42),(-22,22),(-2,38)],22,-62)
ax.set_title("Cutaway: sensors on the floor, battery + charger on the plate, ESP32-S3 on top, lid above",fontsize=11)
import matplotlib.patches as mp
ax.legend(handles=[mp.Patch(color=c,label=n) for n,c in cols.items()]+[mp.Patch(color='#cfcfcf',label='mid plate')],loc='upper left',fontsize=9)
plt.tight_layout(); plt.savefig("out/preview_2_cutaway.png",dpi=130); plt.close()

# 3. underside (skin side) + top openings
fig=plt.figure(figsize=(12,5))
ax=fig.add_subplot(121,projection='3d'); draw(ax,mb,'#2a9aa5',light=np.array([0.3,-0.4,-0.9]))
setup(ax,[(-45,45),(-50,50),(0,22)],-50,-60); ax.set_title("Skin side: sensor window",fontsize=11)
ax=fig.add_subplot(122,projection='3d'); draw(ax,mb,'#2a9aa5')
setup(ax,[(-45,45),(-30,30),(0,22)],30,30); ax.set_title("ESP32-S3 USB-C notch (+X end), switch slot",fontsize=11)
plt.tight_layout(); plt.savefig("out/preview_3_details.png",dpi=130); plt.close()
print("ok")

import numpy as np
from PIL import Image

def detect(path):
    try:
        import cv2
    except ImportError:
        return []  # Agent/manual source-pixel crop remains available.
    rgb=np.asarray(Image.open(path).convert('RGB'))
    gray=cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    hsv=cv2.cvtColor(rgb,cv2.COLOR_RGB2HSV)
    height,width=gray.shape
    candidates=[]
    # Flat page gutters can isolate panels even when edge contours have gaps.
    # Measure each photo independently, preserving odd widths and inset panels.
    sample=rgb[::16,::16].reshape(-1,3)
    colors,counts=np.unique(sample,axis=0,return_counts=True)
    if counts.max()>=.12*len(sample):
        bg=colors[counts.argmax()].astype(int)
        mask=cv2.bitwise_not(cv2.inRange(rgb,tuple(map(int,bg-3)),tuple(map(int,bg+3))))
        panels,_=cv2.findContours(mask,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        for contour in panels:
            x,y,w,h=cv2.boundingRect(contour)
            if w<width*.08 or h<height*.05 or w*h>width*height*.55 or w/h>4:
                continue
            if cv2.contourArea(contour)<.97*w*h:
                continue
            tile=gray[y:y+h,x:x+w]
            hist=cv2.calcHist([tile],[0],None,[64],[0,256]).ravel()
            prob=hist[hist>0]/tile.size
            entropy=float(-(prob*np.log2(prob)).sum())
            if entropy<3.1 or tile.std()<18:
                continue
            fraction=float((hsv[y:y+h,x:x+w,1]>45).mean())
            candidates.append({'box':[x,y,x+w,y+h],'entropy':round(entropy,3),'color_fraction':round(fraction,3)})
    for low,high in [(25,80),(50,140),(90,200)]:
        edges=cv2.Canny(gray,low,high)
        edges=cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
        contours,_=cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x,y,w,h=cv2.boundingRect(contour)
            if w<width*.105 or h<height*.055 or w*h<width*height*.004 or w*h>width*height*.55:
                continue
            area=cv2.contourArea(contour)
            if area/(w*h)<.86:
                continue
            approx=cv2.approxPolyDP(contour,.018*cv2.arcLength(contour,True),True)
            if len(approx)!=4 or not cv2.isContourConvex(approx):
                continue
            inside=gray[y+3:y+h-3,x+3:x+w-3]
            sat=hsv[y+3:y+h-3,x+3:x+w-3,1]
            hist=cv2.calcHist([inside],[0],None,[64],[0,256]).ravel()
            prob=hist/(hist.sum()+1e-9)
            entropy=float(-(prob[prob>0]*np.log2(prob[prob>0])).sum())
            color_fraction=float((sat>45).mean())
            std=float(inside.std())
            if entropy<4.55 or color_fraction<.10 or std<22:
                continue
            box=[x+3,y+3,x+w-3,y+h-3]
            if w/h>4.0:
                colored=(sat>45).mean(axis=0)
                active=cv2.medianBlur((colored>.38).astype(np.uint8).reshape(1,-1),9).ravel()
                spans=[];start=None
                for index,value in enumerate(np.r_[active,0]):
                    if value and start is None:start=index
                    if not value and start is not None:
                        spans.append((start,index));start=None
                if spans:
                    left,right=max(spans,key=lambda span:span[1]-span[0])
                    if .35*w<right-left<.88*w:
                        rows=(sat[:,left:right]>45).mean(axis=1)>.30
                        ys=np.where(rows)[0]
                        if len(ys):box=[x+3+left,y+3+int(ys.min()),x+3+right,y+3+int(ys.max())+1]
            score=entropy+min(color_fraction,.7)
            duplicate=False
            for other in candidates:
                a=other['box']
                iw=max(0,min(a[2],box[2])-max(a[0],box[0]));ih=max(0,min(a[3],box[3])-max(a[1],box[1]))
                intersection=iw*ih
                union=(a[2]-a[0])*(a[3]-a[1])+(box[2]-box[0])*(box[3]-box[1])-intersection
                if intersection/max(union,1)>.90:
                    duplicate=True
                    break
            if not duplicate:
                candidates.append({'box':box,'entropy':round(entropy,3),'color_fraction':round(color_fraction,3),'score':score})
    # Keep the smallest photographic rectangle when an outer card also encloses it.
    selected=[]
    for c in candidates:
        a=c['box'];aa=(a[2]-a[0])*(a[3]-a[1])
        enclosing=False
        contained=0
        for other in candidates:
            if other is c:continue
            b=other['box'];ba=(b[2]-b[0])*(b[3]-b[1])
            intersection=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
            if ba<aa*.88 and ba>aa*.35 and intersection/ba>.96:
                enclosing=True
                break
            if ba<aa*.88 and ba>aa*.03 and intersection/ba>.96:
                contained+=1
        if contained>=2:enclosing=True
        if not enclosing:selected.append(c)
    selected.sort(key=lambda c:(round(c['box'][1]/max(height*.045,1)),c['box'][0]))
    return [{'id':f'R{i+1:02d}','box':c['box'],'entropy':c['entropy'],'color_fraction':c['color_fraction']} for i,c in enumerate(selected)]

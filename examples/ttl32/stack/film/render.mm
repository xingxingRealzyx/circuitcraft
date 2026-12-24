// Offscreen Metal renderer for the TTL32 assembly and terminal film.
// clang++ -std=c++17 -fobjc-arc -O2 -framework Foundation -framework Metal render.mm -o render
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <cstdio>
#include <vector>
#include <cmath>
#include <algorithm>
#include <fstream>
#include <string>
#include <stdexcept>
using namespace std;
struct Object {
    float pos[4], dim[4], tint[4], attr[4], extra[4];
};
struct Frame {
    float eye[4], target[4], motion[4], info[4], grade[4], clip[4];
};
struct Vertex {
    float direction[4], normal[4];
};
template <typename T> vector<T> file(const string &path) {
    ifstream stream(path, ios::binary | ios::ate);
    if (!stream || size_t(stream.tellg()) % sizeof(T))
        throw runtime_error("Invalid input " + path);
    vector<T> data(size_t(stream.tellg()) / sizeof(T));
    stream.seekg(0);
    stream.read((char *)data.data(), data.size() * sizeof(T));
    return data;
}
static void require(bool ok, NSError *error = nil) {
    if (!ok) {
        NSLog(@"Metal error %@", error);
        exit(2);
    }
}
vector<Vertex> geometry(int shape) {
    vector<Vertex> v;
    auto quad = [&](Vertex a, Vertex b, Vertex c, Vertex d) {
        v.insert(v.end(), {a, b, c, a, c, d});
    };
    if (shape == 4) { // Shared cross-sections along a straight IDC tail and its R6.04 return.
        auto p = [](int i, float side, float face, int normal) -> Vertex {
            float a = i < 0 ? 0.f : float(i * M_PI / 64.);
            float r = 6.04f + .3175f * face;
            float x = i < 0 ? 43.29f : (66.46f + r * sinf(a));
            float z = 1.16f + r * cosf(a);
            Vertex vertex = {{x, side, z, 0}, {face * sinf(a), 0, face * cosf(a), 0}};
            if (normal == 1)
                vertex.normal[0] = vertex.normal[2] = 0, vertex.normal[1] = side;
            if (normal == 2)
                vertex.normal[0] = -1, vertex.normal[2] = 0;
            if (normal == 3)
                vertex.normal[0] = 0, vertex.normal[2] = -1;
            return vertex;
        };
        for (int i = -1; i < 32; i++) {
            for (float s : {-1.f, 1.f}) {
                quad(p(i, -1, s, 0), p(i, 1, s, 0), p(i + 1, 1, s, 0), p(i + 1, -1, s, 0));
                quad(p(i, s, -1, 1), p(i, s, 1, 1), p(i + 1, s, 1, 1), p(i + 1, s, -1, 1));
            }
        }
        for (int i : {-1, 32}) {
            int n = i == -1 ? 2 : 3;
            quad(p(i, -1, -1, n), p(i, -1, 1, n), p(i, 1, 1, n), p(i, 1, -1, n));
        }
        return v;
    }
    if (shape == 3) { // tessellated CRT tube
        const int n = 48;
        auto point = [](int x, int z) -> Vertex {
            float a = 2.f * x / n - 1, b = 2.f * z / n - 1;
            return {{a, -1, b, 0}, {0, -1, 0, 0}};
        };
        for (int x = 0; x < n; x++)
            for (int z = 0; z < n; z++)
                quad(point(x, z), point(x + 1, z), point(x + 1, z + 1), point(x, z + 1));
    } else if (shape == 2) {
        auto p = [](int i, float z, float cap) -> Vertex {
            float a = i * 2 * M_PI / 16, x = cos(a), y = sin(a);
            return {{x, y, z, 0}, {cap ? 0.f : x, cap ? 0.f : y, cap * z, 0}};
        };
        for (int i = 0; i < 16; i++) {
            quad(p(i, -1, 0), p(i + 1, -1, 0), p(i + 1, 1, 0), p(i, 1, 0));
            for (float k : {-1.f, 1.f})
                v.insert(v.end(), {p(i, k, 1), p(i + 1, k, 1), {{0, 0, k, 0}, {0, 0, k, 0}}});
        }
    } else {
        auto corner = [](int bits, int axis) -> Vertex {
            Vertex a = {};
            for (int j = 0; j < 3; j++)
                a.direction[j] = (bits & (1 << j)) ? 1 : -1;
            a.normal[axis] = a.direction[axis];
            return a;
        };
        for (int axis = 0; axis < 3; axis++) {
            int u = (axis + 1) % 3, w = (axis + 2) % 3;
            for (int k : {0, 1 << axis})
                quad(corner(k, axis), corner(k | 1 << u, axis), corner(k | 1 << u | 1 << w, axis),
                     corner(k | 1 << w, axis));
            if (shape)
                for (int i = 0; i < 8; i++)
                    if (!(i & (1 << axis))) {
                        int j = i | (1 << axis);
                        quad(corner(i, u), corner(j, u), corner(j, w), corner(i, w));
                    }
        }
        if (shape)
            for (int i = 0; i < 8; i++)
                for (int j = 0; j < 3; j++)
                    v.push_back(corner(i, j));
    }
    return v;
}
int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc < 6) {
            fprintf(stderr, "render shader.metal width height first end [stride]\n");
            return 2;
        }
        int w = atoi(argv[2]), h = atoi(argv[3]), first = atoi(argv[4]), last = atoi(argv[5]),
            stride = argc > 6 ? atoi(argv[6]) : 1;
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        require(dev != nil);
        NSError *err = nil;
        auto src = [NSString stringWithContentsOfFile:[NSString stringWithUTF8String:argv[1]]
                                             encoding:NSUTF8StringEncoding
                                                error:&err];
        require(src != nil, err);
        id<MTLLibrary> lib = [dev newLibraryWithSource:src options:nil error:&err];
        require(lib != nil, err);
        auto pipeline = [&](NSString *vs, NSString *ps, MTLPixelFormat fmt, bool z) {
            auto d = [MTLRenderPipelineDescriptor new];
            d.vertexFunction = [lib newFunctionWithName:vs];
            d.fragmentFunction = [lib newFunctionWithName:ps];
            d.colorAttachments[0].pixelFormat = fmt;
            if (z)
                d.depthAttachmentPixelFormat = MTLPixelFormatDepth32Float;
            auto p = [dev newRenderPipelineStateWithDescriptor:d error:&err];
            require(p != nil, err);
            return p;
        };
        auto stage = pipeline(@"scene", @"shade", MTLPixelFormatRGBA16Float, true);
        auto post = pipeline(@"full", @"develop", MTLPixelFormatBGRA8Unorm, false);
        auto tex = [&](MTLPixelFormat fmt, int wi, int he, bool mip, bool shared) {
            auto d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt
                                                                        width:wi
                                                                       height:he
                                                                    mipmapped:mip];
            d.storageMode = shared ? MTLStorageModeShared : MTLStorageModePrivate;
            d.usage = MTLTextureUsageShaderRead | MTLTextureUsageRenderTarget;
            auto t = [dev newTextureWithDescriptor:d];
            require(t != nil);
            return t;
        };
        const int W = w * 2, H = h * 2;
        auto film = tex(MTLPixelFormatRGBA16Float, W, H, true, false);
        auto z = tex(MTLPixelFormatDepth32Float, W, H, false, false);
        auto output = tex(MTLPixelFormatBGRA8Unorm, w, h, false, true);
        auto queue = [dev newCommandQueue];
        int layers = 0;
        ifstream("textures.txt") >> layers;
        auto desc =
            [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm
                                                               width:1024
                                                              height:1024
                                                           mipmapped:YES];
        desc.textureType = MTLTextureType2DArray;
        desc.arrayLength = layers;
        desc.storageMode = MTLStorageModeShared;
        desc.usage = MTLTextureUsageShaderRead;
        auto atlas = [dev newTextureWithDescriptor:desc];
        for (int i = 0; i < layers; i++) {
            auto img = file<unsigned char>("tex/" + to_string(i) + ".rgba");
            require(img.size() == 4194304);
            [atlas replaceRegion:MTLRegionMake2D(0, 0, 1024, 1024)
                     mipmapLevel:0
                           slice:i
                       withBytes:img.data()
                     bytesPerRow:4096
                   bytesPerImage:4194304];
        }
        auto init = [queue commandBuffer];
        auto bl = [init blitCommandEncoder];
        [bl generateMipmapsForTexture:atlas];
        [bl endEncoding];
        [init commit];
        auto zd = [MTLDepthStencilDescriptor new];
        zd.depthCompareFunction = MTLCompareFunctionGreater;
        zd.depthWriteEnabled = YES;
        auto depth = [dev newDepthStencilStateWithDescriptor:zd];
        auto samples = file<unsigned>("leds.bin");
        auto lights = [dev newBufferWithBytes:samples.data()
                                       length:samples.size() * 4
                                      options:MTLResourceStorageModeShared];
        auto frames = file<Frame>("frames.bin");
        int nv[5];
        id<MTLBuffer> mesh[5], objects[5];
        vector<Object> data[5];
        for (int i = 0; i < 5; i++) {
            auto v = geometry(i);
            nv[i] = int(v.size());
            mesh[i] = [dev newBufferWithBytes:v.data()
                                       length:v.size() * sizeof(Vertex)
                                      options:MTLResourceStorageModeShared];
            data[i] = file<Object>(to_string(i) + ".bin");
            objects[i] = [dev newBufferWithLength:max(size_t(80), data[i].size() * sizeof(Object))
                                          options:MTLResourceStorageModeShared];
            fprintf(stderr, "shape %d: %zu\n", i, data[i].size());
        }
        last = min(last, int(frames.size()));
        vector<unsigned> pixels(w * h);
        double started = CFAbsoluteTimeGetCurrent();
        for (int frame = first; frame < last; frame += stride)
            @autoreleasepool {
                Frame f = frames.at(frame);
                f.eye[3] = float(w) / h;
                auto cmd = [queue commandBuffer];
                auto pass = [MTLRenderPassDescriptor renderPassDescriptor];
                pass.colorAttachments[0].texture = film;
                pass.colorAttachments[0].loadAction = MTLLoadActionClear;
                pass.colorAttachments[0].storeAction = MTLStoreActionStore;
                pass.colorAttachments[0].clearColor = MTLClearColorMake(0.001, 0.0025, 0.005, 0);
                pass.depthAttachment.texture = z;
                pass.depthAttachment.loadAction = MTLLoadActionClear;
                pass.depthAttachment.storeAction = MTLStoreActionDontCare;
                pass.depthAttachment.clearDepth = 0.0;
                auto enc = [cmd renderCommandEncoderWithDescriptor:pass];
                [enc setRenderPipelineState:stage];
                [enc setDepthStencilState:depth];
                [enc setVertexBytes:&f length:sizeof(f) atIndex:2];
                [enc setVertexBuffer:lights offset:0 atIndex:3];
                [enc setFragmentBytes:&f length:sizeof(f) atIndex:0];
                [enc setFragmentTexture:atlas atIndex:0];
                for (int i = 0; i < 5; i++) {
                    auto items = (Object *)[objects[i] contents];
                    int n = 0;
                    for (const auto &o : data[i]) {
                        float board = o.pos[3];
                        if (board >= 0 && o.dim[3] >= 9 && f.motion[0] < 12)
                            continue;
                        if (o.dim[3] == 10 && f.motion[0] < 16)
                            continue;
                        if (board >= 0 && (board < f.clip[0] || board > f.clip[1]))
                            continue;
                        if (board < 0 && !(int(f.clip[2]) & (1 << (-int(board) - 1))))
                            continue;
                        if (o.extra[2] > f.clip[3])
                            continue;
                        items[n++] = o;
                    }
                    if (!n)
                        continue;
                    [enc setVertexBuffer:mesh[i] offset:0 atIndex:0];
                    [enc setVertexBuffer:objects[i] offset:0 atIndex:1];
                    [enc drawPrimitives:MTLPrimitiveTypeTriangle
                            vertexStart:0
                            vertexCount:nv[i]
                          instanceCount:n];
                }
                [enc endEncoding];
                auto b = [cmd blitCommandEncoder];
                [b generateMipmapsForTexture:film];
                [b endEncoding];
                auto outpass = [MTLRenderPassDescriptor renderPassDescriptor];
                outpass.colorAttachments[0].texture = output;
                outpass.colorAttachments[0].loadAction = MTLLoadActionDontCare;
                outpass.colorAttachments[0].storeAction = MTLStoreActionStore;
                auto e = [cmd renderCommandEncoderWithDescriptor:outpass];
                [e setRenderPipelineState:post];
                [e setFragmentTexture:film atIndex:0];
                [e setFragmentTexture:atlas atIndex:1];
                [e setFragmentBytes:&f length:sizeof(f) atIndex:0];
                [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
                [e endEncoding];
                [cmd commit];
                [cmd waitUntilCompleted];
                require(cmd.status == MTLCommandBufferStatusCompleted, cmd.error);
                [output getBytes:pixels.data()
                     bytesPerRow:w * 4
                      fromRegion:MTLRegionMake2D(0, 0, w, h)
                     mipmapLevel:0];
                if (fwrite(pixels.data(), 4, w * h, stdout) != size_t(w * h))
                    return 1;
                if ((frame - first) % 60 == 0)
                    fprintf(stderr, "frame %d at %.1fs\n", frame,
                            CFAbsoluteTimeGetCurrent() - started);
            }
        return 0;
    }
}

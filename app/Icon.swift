import AppKit

// Draw the waveform mark from the FigCraft title bar at each native icon size.
func render(_ size: Int) -> Data {
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
        colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
    )!
    NSGraphicsContext.saveGraphicsState()
    defer { NSGraphicsContext.restoreGraphicsState() }
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)!
    let ctx = NSGraphicsContext.current!.cgContext
    ctx.scaleBy(x: CGFloat(size) / 1024, y: CGFloat(size) / 1024)
    let tile = NSBezierPath(roundedRect: NSRect(x: 101, y: 101, width: 822, height: 822),
                            xRadius: 201, yRadius: 201)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -12), blur: 22,
                  color: NSColor.black.withAlphaComponent(0.30).cgColor)
    NSColor.black.setFill()
    tile.fill()
    ctx.restoreGState()
    NSColor(srgbRed: 0.20, green: 0.37, blue: 0.87, alpha: 1).setFill()
    tile.fill()
    NSColor.white.setStroke()
    let path = NSBezierPath()
    path.move(to: CGPoint(x: 224,y: 466))
    for (x,y) in [(330,466),(435,734),(560,315),(665,537),(800,537)] {
        path.line(to: CGPoint(x:x,y:y))
    }
    path.lineJoinStyle = .round
    path.lineCapStyle = .round
    path.lineWidth = size < 64 ? 74 : 56
    path.stroke()
    return bitmap.representation(using: .png, properties: [:])!
}

let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
for points in [16, 32, 128, 256, 512] {
    for factor in [1, 2] {
        let suffix = factor == 2 ? "@2x" : ""
        try render(points * factor)
            .write(to: folder.appendingPathComponent("icon_\(points)x\(points)\(suffix).png"))
    }
}

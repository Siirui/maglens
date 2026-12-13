// Text lines with boxes from Apple's on-device OCR. usage: ocr <image>...  -> one JSON object per image on stdout
import Foundation
import Vision
import ImageIO

for path in CommandLine.arguments.dropFirst() {
    autoreleasepool {
        let url = URL(fileURLWithPath: path)
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let img = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
            FileHandle.standardError.write("cannot read \(path)\n".data(using: .utf8)!); return
        }
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.recognitionLanguages = ["ja-JP", "en-US"]
        req.usesLanguageCorrection = true
        req.automaticallyDetectsLanguage = false
        let handler = VNImageRequestHandler(cgImage: img, options: [:])
        do { try handler.perform([req]) } catch { FileHandle.standardError.write("\(error)\n".data(using: .utf8)!); return }
        var lines: [[String: Any]] = []
        for obs in req.results ?? [] {
            guard let top = obs.topCandidates(1).first else { continue }
            let b = obs.boundingBox      // normalized, origin bottom-left
            lines.append(["text": top.string, "conf": top.confidence,
                          "bbox": [b.minX, 1 - b.maxY, b.maxX, 1 - b.minY]])
        }
        let out: [String: Any] = ["path": path, "w": img.width, "h": img.height, "lines": lines]
        do {
            let data = try JSONSerialization.data(withJSONObject: out, options: [])
            FileHandle.standardOutput.write(data); FileHandle.standardOutput.write("\n".data(using: .utf8)!)
        } catch {
            FileHandle.standardError.write("json failed \(path): \(error)\n".data(using: .utf8)!)
        }
    }
}

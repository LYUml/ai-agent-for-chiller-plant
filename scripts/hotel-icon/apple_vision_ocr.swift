import Foundation
import ImageIO
import Vision

struct Observation: Codable {
    let text: String
    let confidence: Float
    let x: Double
    let y: Double
}

guard CommandLine.arguments.count == 2 else {
    fputs("usage: apple_vision_ocr.swift IMAGE\n", stderr)
    exit(2)
}

let imageURL = URL(fileURLWithPath: CommandLine.arguments[1])
guard let source = CGImageSourceCreateWithURL(imageURL as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
    fputs("OCR failed: image could not be decoded\n", stderr)
    exit(1)
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
request.recognitionLanguages = ["en-US"]

do {
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    try handler.perform([request])
    let observations = (request.results ?? []).compactMap { item -> Observation? in
        guard let candidate = item.topCandidates(1).first else { return nil }
        return Observation(
            text: candidate.string,
            confidence: candidate.confidence,
            x: item.boundingBox.minX,
            y: item.boundingBox.maxY
        )
    }.sorted {
        if abs($0.y - $1.y) > 0.02 { return $0.y > $1.y }
        return $0.x < $1.x
    }
    let data = try JSONEncoder().encode(observations)
    FileHandle.standardOutput.write(data)
} catch {
    fputs("OCR failed: \(error.localizedDescription)\n", stderr)
    exit(1)
}

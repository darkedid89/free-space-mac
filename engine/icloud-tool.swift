// icloud-tool — tiny helper for icloud-offload.py (build: swiftc -O icloud-tool.swift -o icloud-tool)
//   icloud-tool status <path>...    tab-separated: ubiquitous, uploaded, uploading, downloadStatus, uploadError, path
//   icloud-tool evict <path>...     drop the local copy, only if the item is already uploaded
//   icloud-tool download <path>...  ask iCloud to download the item
import Foundation

let args = CommandLine.arguments
guard args.count >= 3, ["status", "evict", "download"].contains(args[1]) else {
    FileHandle.standardError.write("usage: icloud-tool status|evict|download <path>...\n".data(using: .utf8)!)
    exit(2)
}
let fm = FileManager.default
var rc: Int32 = 0

for p in args[2...] {
    let url = URL(fileURLWithPath: p)
    do {
        switch args[1] {
        case "status":
            let v = try url.resourceValues(forKeys: [.isUbiquitousItemKey, .ubiquitousItemIsUploadedKey,
                                                     .ubiquitousItemIsUploadingKey, .ubiquitousItemDownloadingStatusKey,
                                                     .ubiquitousItemUploadingErrorKey])
            let err = (v.ubiquitousItemUploadingError?.localizedDescription ?? "").replacingOccurrences(of: "\t", with: " ")
            print([String(v.isUbiquitousItem ?? false), String(v.ubiquitousItemIsUploaded ?? false),
                   String(v.ubiquitousItemIsUploading ?? false),
                   v.ubiquitousItemDownloadingStatus?.rawValue ?? "none", err, p].joined(separator: "\t"))
        case "evict":
            let v = try url.resourceValues(forKeys: [.ubiquitousItemIsUploadedKey])
            guard v.ubiquitousItemIsUploaded == true else { print("not-uploaded\t\(p)"); rc = 1; continue }
            try fm.evictUbiquitousItem(at: url)
            print("evicted\t\(p)")
        default:
            try fm.startDownloadingUbiquitousItem(at: url)
            print("requested\t\(p)")
        }
    } catch {
        print("error\t\(error.localizedDescription.replacingOccurrences(of: "\t", with: " "))\t\(p)")
        rc = 1
    }
}
exit(rc)

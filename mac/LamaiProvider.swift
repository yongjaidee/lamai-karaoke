// One lookup per process. No window, listening socket, cookies or persistent service.
import Foundation

struct Lookup: Decodable {
    let video: String
    let term: String?
    let country: String?
    let pin: String?
}

// Keep catalog metadata only; never return preview, audio or artwork URLs.
struct Catalog: Codable {
    struct Track: Codable {
        let trackId: Int?
        let trackName, artistName, collectionName: String?
        let trackTimeMillis: Int?
    }
    let results: [Track]
}

final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

#if !LAMAI_SEARCH
@main
#endif
struct LamaiProvider {
    // The server starts us in library/. Only read a regular file for this exact video.
    static func local(_ video: String) -> String? {
        let dir = open("lyrics", O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
        guard dir >= 0 else { return nil }
        defer { close(dir) }
        for ext in ["lrc", "txt"] {
            let fd = openat(dir, "\(video).\(ext)", O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
            guard fd >= 0 else { continue }
            defer { close(fd) }
            var info = stat()
            guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
                  info.st_size > 0, info.st_size <= 120_000,
                  let data = try? FileHandle(fileDescriptor: fd, closeOnDealloc: false).read(upToCount: 120_001),
                  let text = String(data: data, encoding: .utf8)?
                      .trimmingCharacters(in: CharacterSet(charactersIn: "\u{feff}"))
                      .trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty, text.unicodeScalars.count <= 30_000 else { continue }
            return text
        }
        return nil
    }

    static func catalog(_ input: Lookup) async throws -> Data? {
        guard let term = input.term, !term.isEmpty, term.count <= 200 else { return nil }
        var url = URLComponents(string: "https://itunes.apple.com/search")!
        var selection = URLQueryItem(name: "term", value: term)
        if let pin = input.pin {
            guard pin.range(of: #"^[0-9]{1,16}\z"#, options: .regularExpression) != nil else { return nil }
            url.path = "/lookup"
            selection = URLQueryItem(name: "id", value: pin)
        }
        url.queryItems = [selection, URLQueryItem(name: "entity", value: "song"),
                          URLQueryItem(name: "country", value: input.country == "th" ? "th" : "us"),
                          URLQueryItem(name: "limit", value: "10")]
        url.percentEncodedQuery = url.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        guard let endpoint = url.url else { return nil }
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForResource = 5
        config.httpShouldSetCookies = false
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (data, response) = try await session.data(from: endpoint)
        guard (response as? HTTPURLResponse)?.statusCode == 200, data.count <= 512_000 else { return nil }
        return try JSONEncoder().encode(JSONDecoder().decode(Catalog.self, from: data))
    }

    static func main() async {
        let data = FileHandle.standardInput.readDataToEndOfFile()
        guard let input = try? JSONDecoder().decode(Lookup.self, from: data),
              input.video.range(of: #"^[A-Za-z0-9_-]{11}\z"#, options: .regularExpression) != nil else { exit(2) }
        if let text = local(input.video) {
            FileHandle.standardOutput.write(try! JSONEncoder().encode(["local": text]))
        } else if let data = try? await catalog(input) {
            FileHandle.standardOutput.write(data)
        } else { print("{}") }
    }
}

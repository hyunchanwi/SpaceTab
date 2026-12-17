// One read-only subscription after publishing. No GitHub token or signing keys needed.
import Foundation

struct Release: Decodable {
    let type: String
    let build: String
    let version: String
}

guard CommandLine.arguments.count == 4,
      let url = URL(string: CommandLine.arguments[1]),
      url.scheme == "wss", url.host?.hasSuffix(".workers.dev") == true,
      url.user == nil, url.password == nil, url.port == nil || url.port == 443,
      url.path == "/events", url.query == nil, url.fragment == nil else { exit(2) }

let config = URLSessionConfiguration.ephemeral
config.httpCookieStorage = nil
config.urlCredentialStorage = nil
config.urlCache = nil
let session = URLSession(configuration: config)
let stream = session.webSocketTask(with: url)
stream.maximumMessageSize = 4096
stream.resume()
stream.receive { message in
    guard case let .success(.string(text)) = message,
          let hint = try? JSONDecoder().decode(Release.self, from: Data(text.utf8)),
          hint.type == "release",
          hint.build == CommandLine.arguments[2],
          hint.version == CommandLine.arguments[3] else {
        stream.cancel(with: .goingAway, reason: nil)
        exit(1)
    }
    stream.cancel(with: .normalClosure, reason: nil)
    exit(0)
}
DispatchQueue.global().asyncAfter(deadline: .now() + 15) { exit(1) }
dispatchMain()

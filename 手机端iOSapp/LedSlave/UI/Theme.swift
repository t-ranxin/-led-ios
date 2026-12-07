import SwiftUI

/// 和 Android 版同一套色板，现场两块屏放在一起不违和。
enum Theme {
    static let bg = Color(hex: 0x0B0F14)
    static let card = Color(hex: 0x141A22)
    static let stroke = Color(hex: 0x223040)
    static let text = Color(hex: 0xE8F1F5)
    static let sub = Color(hex: 0x8A9BA8)
    static let accent = Color(hex: 0x38F5B0)
    static let warn = Color(hex: 0xFFB020)
    static let field = Color(hex: 0x0F151C)
    static let secondaryFill = Color(hex: 0x1B2530)
    static let logText = Color(hex: 0x9FB3C0)
}

extension Color {
    init(hex: UInt32) {
        let red = Double((hex >> 16) & 0xFF) / 255.0
        let green = Double((hex >> 8) & 0xFF) / 255.0
        let blue = Double(hex & 0xFF) / 255.0
        self.init(red: red, green: green, blue: blue)
    }
}

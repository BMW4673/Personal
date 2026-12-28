import SwiftUI

/// Vector FileBug badge with 6 insect legs and a split spotted shell (elytra) that swings open
/// while working to expose the flapping translucent folder-wings underneath.
struct FileBugAnimatedIcon: View {
    let isWorking: Bool
    var size: CGFloat = 46

    @Environment(\.colorScheme) private var colorScheme
    @State private var shellOpen = false
    @State private var wingBeat = false
    @State private var isHovered = false
    @State private var pendingFlaps = 0
    @State private var isFlappingClick = false
    @State private var clickFlapTask: Task<Void, Never>?

    private var shellColor: Color {
        colorScheme == .dark
            ? Color(red: 0.34, green: 0.42, blue: 0.54)
            : Color(red: 0.176, green: 0.216, blue: 0.282)
    }

    private var underbodyColor: Color {
        colorScheme == .dark
            ? Color(red: 0.16, green: 0.20, blue: 0.27)
            : Color(red: 0.08, green: 0.10, blue: 0.14)
    }

    private var headColor: Color {
        colorScheme == .dark
            ? Color(red: 0.22, green: 0.27, blue: 0.36)
            : Color(red: 0.102, green: 0.125, blue: 0.173)
    }

    private var wingColor: Color {
        colorScheme == .dark
            ? Color(red: 0.42, green: 0.76, blue: 1.0).opacity(0.82)
            : Color(red: 0.26, green: 0.62, blue: 0.94).opacity(0.80)
    }

    private var spotColor: Color {
        Color(red: 0.388, green: 0.78, blue: 0.98).opacity(colorScheme == .dark ? 0.90 : 0.85)
    }

    private var badgeBackground: Color {
        colorScheme == .dark
            ? Color.white.opacity(0.08)
            : Color(red: 0.91, green: 0.95, blue: 1.0)
    }

    var body: some View {
        let shellW = size * 0.44
        let shellH = size * 0.50
        let hinge = UnitPoint(x: 0.5, y: 0.14)

        ZStack {
            RoundedRectangle(cornerRadius: size * 0.24, style: .continuous)
                .fill(badgeBackground)
                .overlay(
                    RoundedRectangle(cornerRadius: size * 0.24, style: .continuous)
                        .stroke(Color.blue.opacity(colorScheme == .dark ? 0.35 : 0.22), lineWidth: 1)
                )

            ZStack {
                // 6 Legs & Antennae
                BugAppendagesShape()
                    .stroke(headColor, style: StrokeStyle(lineWidth: max(1.4, size * 0.042), lineCap: .round, lineJoin: .round))
                    .frame(width: size * 0.78, height: size * 0.74)

                // Dark abdomen exposed beneath the open shell
                Ellipse()
                    .fill(underbodyColor)
                    .frame(width: shellW * 0.88, height: shellH * 0.90)
                    .offset(y: size * 0.09)

                // Inner Flight Wings (emerge from beneath the open shell & flap)
                FlightWingHalf(isLeft: true)
                    .fill(wingColor)
                    .frame(width: shellW * 1.15, height: shellH * 0.92)
                    .scaleEffect(shellOpen ? 1.0 : 0.55, anchor: hinge)
                    .opacity(shellOpen ? 1.0 : 0.0)
                    .rotationEffect(.degrees(shellOpen ? (wingBeat ? 46 : 22) : 0), anchor: hinge)
                    .offset(y: size * 0.09)

                FlightWingHalf(isLeft: false)
                    .fill(wingColor)
                    .frame(width: shellW * 1.15, height: shellH * 0.92)
                    .scaleEffect(shellOpen ? 1.0 : 0.55, anchor: hinge)
                    .opacity(shellOpen ? 1.0 : 0.0)
                    .rotationEffect(.degrees(shellOpen ? (wingBeat ? -46 : -22) : 0), anchor: hinge)
                    .offset(y: size * 0.09)

                // Left Shell Half (Elytron + 3 spots) swings open left
                ZStack {
                    ShellHalfShape(isLeft: true)
                        .fill(shellColor)
                    Group {
                        Circle().frame(width: size * 0.064, height: size * 0.064).offset(x: -size * 0.095, y: -size * 0.06)
                        Circle().frame(width: size * 0.070, height: size * 0.070).offset(x: -size * 0.125, y: size * 0.04)
                        Circle().frame(width: size * 0.060, height: size * 0.060).offset(x: -size * 0.085, y: size * 0.14)
                    }
                    .foregroundStyle(spotColor)
                }
                .frame(width: shellW, height: shellH)
                .rotationEffect(.degrees(shellOpen ? 36 : 0), anchor: hinge)
                .offset(y: size * 0.09)

                // Right Shell Half (Elytron + 3 spots) swings open right
                ZStack {
                    ShellHalfShape(isLeft: false)
                        .fill(shellColor)
                    Group {
                        Circle().frame(width: size * 0.064, height: size * 0.064).offset(x: size * 0.095, y: -size * 0.06)
                        Circle().frame(width: size * 0.070, height: size * 0.070).offset(x: size * 0.125, y: size * 0.04)
                        Circle().frame(width: size * 0.060, height: size * 0.060).offset(x: size * 0.085, y: size * 0.14)
                    }
                    .foregroundStyle(spotColor)
                }
                .frame(width: shellW, height: shellH)
                .rotationEffect(.degrees(shellOpen ? -36 : 0), anchor: hinge)
                .offset(y: size * 0.09)

                // Head (sits over the shell hinge)
                Circle()
                    .fill(headColor)
                    .frame(width: size * 0.25, height: size * 0.25)
                    .offset(y: -size * 0.14)

                // Glowing Eyes
                HStack(spacing: size * 0.055) {
                    Circle().fill(spotColor).frame(width: size * 0.052, height: size * 0.052)
                    Circle().fill(spotColor).frame(width: size * 0.052, height: size * 0.052)
                }
                .offset(y: -size * 0.16)
            }
            .offset(y: (isWorking || isFlappingClick) && wingBeat ? -size * 0.025 : 0)
        }
        .frame(width: size, height: size)
        .contentShape(Rectangle())
        .onHover { hovering in
            isHovered = hovering
            syncAnimation()
        }
        .onTapGesture {
            triggerClickFlap()
        }
        .onAppear { syncAnimation() }
        .onChange(of: isWorking) { _, _ in
            syncAnimation()
        }
        .onDisappear {
            clickFlapTask?.cancel()
            clickFlapTask = nil
        }
    }

    private func triggerClickFlap() {
        guard !isWorking else { return }
        pendingFlaps += 1
        if !shellOpen {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.68)) {
                shellOpen = true
            }
        }
        guard !isFlappingClick else { return }
        isFlappingClick = true
        clickFlapTask?.cancel()
        clickFlapTask = Task { @MainActor in
            while pendingFlaps > 0 && !isWorking && !Task.isCancelled {
                pendingFlaps -= 1
                withAnimation(.easeOut(duration: 0.08)) {
                    wingBeat = true
                }
                try? await Task.sleep(for: .milliseconds(90))
                guard !Task.isCancelled && !isWorking else { break }
                withAnimation(.easeIn(duration: 0.09)) {
                    wingBeat = false
                }
                try? await Task.sleep(for: .milliseconds(95))
            }
            isFlappingClick = false
            clickFlapTask = nil
            syncAnimation()
        }
    }

    private func syncAnimation() {
        if isWorking {
            clickFlapTask?.cancel()
            clickFlapTask = nil
            pendingFlaps = 0
            isFlappingClick = false
            withAnimation(.spring(response: 0.30, dampingFraction: 0.68)) {
                shellOpen = true
            }
            withAnimation(.easeInOut(duration: 0.13).repeatForever(autoreverses: true)) {
                wingBeat = true
            }
        } else if isHovered || isFlappingClick {
            withAnimation(.spring(response: 0.30, dampingFraction: 0.68)) {
                shellOpen = true
            }
            if !isFlappingClick {
                withAnimation(.easeInOut(duration: 0.20)) {
                    wingBeat = false
                }
            }
        } else {
            withAnimation(.easeInOut(duration: 0.25)) {
                wingBeat = false
                shellOpen = false
            }
        }
    }
}

private struct ShellHalfShape: Shape {
    let isLeft: Bool

    func path(in rect: CGRect) -> Path {
        let fullEllipse = Path(ellipseIn: rect)
        let clipRect = isLeft
            ? CGRect(x: rect.minX, y: rect.minY, width: rect.width * 0.5 - 0.5, height: rect.height)
            : CGRect(x: rect.midX + 0.5, y: rect.minY, width: rect.width * 0.5 - 0.5, height: rect.height)
        return fullEllipse.intersection(Path(clipRect))
    }
}

private struct FlightWingHalf: Shape {
    let isLeft: Bool

    func path(in rect: CGRect) -> Path {
        var p = Path()
        let hx = rect.midX
        let hy = rect.minY + rect.height * 0.14
        if isLeft {
            p.move(to: CGPoint(x: hx, y: hy))
            p.addQuadCurve(
                to: CGPoint(x: rect.minX + rect.width * 0.04, y: rect.maxY * 0.80),
                control: CGPoint(x: rect.minX + rect.width * 0.08, y: rect.midY * 0.72)
            )
            p.addQuadCurve(
                to: CGPoint(x: hx - rect.width * 0.04, y: rect.maxY * 0.88),
                control: CGPoint(x: rect.minX + rect.width * 0.20, y: rect.maxY * 0.96)
            )
            p.closeSubpath()
        } else {
            p.move(to: CGPoint(x: hx, y: hy))
            p.addQuadCurve(
                to: CGPoint(x: rect.maxX - rect.width * 0.04, y: rect.maxY * 0.80),
                control: CGPoint(x: rect.maxX - rect.width * 0.08, y: rect.midY * 0.72)
            )
            p.addQuadCurve(
                to: CGPoint(x: hx + rect.width * 0.04, y: rect.maxY * 0.88),
                control: CGPoint(x: rect.maxX - rect.width * 0.20, y: rect.maxY * 0.96)
            )
            p.closeSubpath()
        }
        return p
    }
}

private struct BugAppendagesShape: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        let w = rect.width
        let h = rect.height
        // Antennae
        p.move(to: CGPoint(x: w * 0.41, y: h * 0.23))
        p.addQuadCurve(to: CGPoint(x: w * 0.35, y: h * 0.04), control: CGPoint(x: w * 0.44, y: h * 0.11))
        p.move(to: CGPoint(x: w * 0.59, y: h * 0.23))
        p.addQuadCurve(to: CGPoint(x: w * 0.65, y: h * 0.04), control: CGPoint(x: w * 0.56, y: h * 0.11))

        // 6 Articulated Legs (3 left, 3 right)
        // Front pair
        p.move(to: CGPoint(x: w * 0.34, y: h * 0.43)); p.addLine(to: CGPoint(x: w * 0.18, y: h * 0.35)); p.addLine(to: CGPoint(x: w * 0.11, y: h * 0.26))
        p.move(to: CGPoint(x: w * 0.66, y: h * 0.43)); p.addLine(to: CGPoint(x: w * 0.82, y: h * 0.35)); p.addLine(to: CGPoint(x: w * 0.89, y: h * 0.26))
        // Middle pair
        p.move(to: CGPoint(x: w * 0.30, y: h * 0.58)); p.addLine(to: CGPoint(x: w * 0.13, y: h * 0.56)); p.addLine(to: CGPoint(x: w * 0.06, y: h * 0.63))
        p.move(to: CGPoint(x: w * 0.70, y: h * 0.58)); p.addLine(to: CGPoint(x: w * 0.87, y: h * 0.56)); p.addLine(to: CGPoint(x: w * 0.94, y: h * 0.63))
        // Rear pair
        p.move(to: CGPoint(x: w * 0.33, y: h * 0.73)); p.addLine(to: CGPoint(x: w * 0.18, y: h * 0.82)); p.addLine(to: CGPoint(x: w * 0.12, y: h * 0.93))
        p.move(to: CGPoint(x: w * 0.67, y: h * 0.73)); p.addLine(to: CGPoint(x: w * 0.82, y: h * 0.82)); p.addLine(to: CGPoint(x: w * 0.88, y: h * 0.93))
        return p
    }
}

// First launch must work without system Python, Tk, a browser, or a listening port.
#import <Cocoa/Cocoa.h>
#import <signal.h>
#import <unistd.h>

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc != 3) return 2;
        NSString *status = [NSString stringWithUTF8String:argv[1]];
        NSString *diagnostics = [NSString stringWithUTF8String:argv[2]];
        pid_t owner = getppid();
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        if ([status isEqualToString:@"--busy"]) {
            NSAlert *busy = [NSAlert new];
            busy.messageText = @"猫听转文字正在启动";
            busy.informativeText = @"请查看已打开的窗口。如果旧版一直停在准备页面，请退出旧版后再打开新下载的应用。";
            [busy addButtonWithTitle:@"好"];
            [NSApp activateIgnoringOtherApps:YES];
            [busy runModal];
            return 0;
        }
        NSWindow *panel = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 450, 148)
            styleMask:NSWindowStyleMaskTitled backing:NSBackingStoreBuffered defer:NO];
        panel.title = @"猫听转文字";
        panel.releasedWhenClosed = NO;
        NSTextField *heading = [NSTextField labelWithString:@"正在打开猫听转文字"];
        heading.font = [NSFont boldSystemFontOfSize:18];
        heading.frame = NSMakeRect(26, 91, 402, 26);
        NSTextField *detail = [NSTextField wrappingLabelWithString:@""];
        detail.font = [NSFont systemFontOfSize:14];
        detail.textColor = NSColor.secondaryLabelColor;
        detail.frame = NSMakeRect(26, 43, 400, 42);
        NSProgressIndicator *bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(26, 20, 398, 16)];
        bar.indeterminate = YES;
        [bar startAnimation:nil];
        [panel.contentView addSubview:heading];
        [panel.contentView addSubview:detail];
        [panel.contentView addSubview:bar];
        [panel center];
        [panel makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        NSDate *started = [NSDate date];
        [NSTimer scheduledTimerWithTimeInterval:0.25 repeats:YES block:^(NSTimer *timer) {
            NSData *bytes = [NSData dataWithContentsOfFile:status];
            NSDictionary *info = bytes ? [NSJSONSerialization JSONObjectWithData:bytes options:0 error:nil] : nil;
            if ([info[@"error"] length]) {
                [timer invalidate];
                [panel orderOut:nil];
                NSAlert *alert = [NSAlert new];
                alert.messageText = @"猫听转文字未能启动";
                alert.informativeText = info[@"error"];
                [alert addButtonWithTitle:@"关闭"];
                [alert addButtonWithTitle:@"查看诊断"];
                if ([alert runModal] == NSAlertSecondButtonReturn)
                    [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:diagnostics]];
                [NSApp terminate:nil];
                return;
            }
            if ([info[@"done"] boolValue] || getppid() != owner || kill(owner, 0) != 0) {
                [NSApp terminate:nil];
                return;
            }
            if (info[@"title"]) heading.stringValue = info[@"title"];
            NSInteger elapsed = (NSInteger)-started.timeIntervalSinceNow;
            detail.stringValue = [NSString stringWithFormat:@"%@%@", info[@"message"] ?: @"",
                elapsed >= 3 ? [NSString stringWithFormat:@"  已用 %ld 秒", (long)elapsed] : @""];
        }];
        [NSApp run];
    }
    return 0;
}

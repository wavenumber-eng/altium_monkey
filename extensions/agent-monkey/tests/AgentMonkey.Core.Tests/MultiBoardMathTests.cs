#nullable enable

using System;
using AgentMonkey.Core.DesignObjects;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class MultiBoardMathTests
{
    [Fact]
    public void Identity_pose_produces_identity_matrix_and_round_trips()
    {
        var pose = new MultiBoardMath.Pose3D(0, 0, 0, 0, 0, 0);
        double[] m = MultiBoardMath.FromPose(pose);
        Assert.Equal(1.0, m[0], 6);
        Assert.Equal(1.0, m[5], 6);
        Assert.Equal(1.0, m[10], 6);
        Assert.Equal(1.0, m[15], 6);
        Assert.Equal(pose, MultiBoardMath.ToPose(m));
    }

    [Theory]
    [InlineData(10.5, -25.0, 12.25, 0, 0, 0)]
    [InlineData(50.0, 20.0, 5.0, 0, 0, 90)]
    [InlineData(0.0, 0.0, 15.0, 180, 0, 0)]
    [InlineData(12.3, 45.6, -7.8, 30, -45, 60)]
    public void Arbitrary_poses_round_trip_in_millimetres_and_degrees(double x, double y, double z, double rx, double ry, double rz)
    {
        var original = new MultiBoardMath.Pose3D(x, y, z, rx, ry, rz);
        double[] m = MultiBoardMath.FromPose(original);
        // Row-vector SharpDX/Altium MBA convention: translation is in row 3 (indices 12..14), column 3 is (0,0,0,1).
        Assert.Equal(x, m[12], 6);
        Assert.Equal(y, m[13], 6);
        Assert.Equal(z, m[14], 6);
        Assert.Equal(0.0, m[3], 6);
        Assert.Equal(0.0, m[7], 6);
        Assert.Equal(0.0, m[11], 6);
        Assert.Equal(1.0, m[15], 6);
        MultiBoardMath.Pose3D back = MultiBoardMath.ToPose(m);
        Assert.Equal(original.X, back.X, 4);
        Assert.Equal(original.Y, back.Y, 4);
        Assert.Equal(original.Z, back.Z, 4);
        Assert.Equal(original.RotationX, back.RotationX, 4);
        Assert.Equal(original.RotationY, back.RotationY, 4);
        Assert.Equal(original.RotationZ, back.RotationZ, 4);
    }

    [Theory]
    [InlineData(10.0, 20.0, 30.0, 15.0, 90.0, 40.0)]
    [InlineData(-5.0, 12.5, 0.0, 25.0, -90.0, -30.0)]
    public void Gimbal_lock_poses_preserve_transform_matrix(double x, double y, double z, double rx, double ry, double rz)
    {
        var original = new MultiBoardMath.Pose3D(x, y, z, rx, ry, rz);
        double[] m1 = MultiBoardMath.FromPose(original);
        MultiBoardMath.Pose3D decomposed = MultiBoardMath.ToPose(m1);
        double[] m2 = MultiBoardMath.FromPose(decomposed);
        for (int i = 0; i < 16; i++)
        {
            Assert.Equal(m1[i], m2[i], 4);
        }
    }

    [Fact]
    public void Non_finite_pose_is_rejected()
    {
        Assert.Throws<ArgumentException>(() => MultiBoardMath.FromPose(new MultiBoardMath.Pose3D(double.NaN, 0, 0, 0, 0, 0)));
        Assert.Throws<ArgumentException>(() => MultiBoardMath.ToPose(new double[4]));
    }
}
